"""Unit tests for GitIndexer."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest

from repowise.core.co_change import parse_partners
from repowise.core.ingestion.git_indexer import GitIndexer
from repowise.core.ingestion.git_indexer.co_change import (
    _partner_records,
    _strongest_partners,
    _WalkTally,
    compute_co_changes_and_entropy,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_commit(
    message: str = "feat: add feature X to the system",
    author_name: str = "Alice",
    author_email: str = "alice@example.com",
    hexsha: str = "abcd1234",
    committed_datetime: datetime | None = None,
    parents: list | None = None,
):
    """Return a lightweight mock commit object mimicking gitpython's Commit."""
    c = MagicMock()
    c.message = message
    c.hexsha = hexsha
    c.author.name = author_name
    c.author.email = author_email
    c.committed_datetime = committed_datetime or datetime.now(UTC)
    c.parents = parents if parents is not None else [MagicMock()]
    return c


def _make_diff(b_path: str, a_path: str | None = None):
    """Return a lightweight mock diff entry."""
    d = MagicMock()
    d.b_path = b_path
    d.a_path = a_path or b_path
    return d


# ---------------------------------------------------------------------------
# 1. test_significant_commit_filter
# ---------------------------------------------------------------------------


def _iso(ts: int) -> str:
    """Git ``%cI`` for a unix timestamp — the offset field the parser expects."""
    return datetime.fromtimestamp(int(ts), UTC).isoformat()


class TestSignificantCommitFilter:
    """Merges, bumps, chore, and bot commits are filtered out; normal commits pass.

    Revert commits are kept (high signal for risk and decision archaeology).
    Soft-skip prefixes (chore:, ci:, style:, build:, release:, Bump) are
    normally filtered but rescued when the message contains a decision-signal
    keyword (e.g. "build: migrate from webpack to vite").
    """

    def test_significant_commit_filter(self) -> None:
        indexer = GitIndexer("/tmp/repo")

        # --- Should be filtered (return False) ---

        # Hard-skip: merge commits are always noise
        assert indexer._is_significant_commit("Merge branch 'main' into feature", "Alice") is False

        # Soft-skip: conventional prefixes without decision signal
        assert (
            indexer._is_significant_commit("Bump lodash from 4.17.15 to 4.17.21", "Alice") is False
        )
        assert (
            indexer._is_significant_commit("chore: update dependencies across the board", "Alice")
            is False
        )
        assert (
            indexer._is_significant_commit("ci: fix the github actions workflow", "Alice") is False
        )
        assert (
            indexer._is_significant_commit("style: run prettier on the codebase", "Alice") is False
        )
        assert (
            indexer._is_significant_commit("build: update webpack config for prod", "Alice")
            is False
        )
        assert (
            indexer._is_significant_commit("release: v2.3.0 official release cut", "Alice") is False
        )

        # Author-based filtering (bot accounts)
        assert (
            indexer._is_significant_commit(
                "chore(deps): bump axios from 0.21.1 to 0.21.2",
                "dependabot[bot]",
            )
            is False
        )
        assert (
            indexer._is_significant_commit(
                "fix(deps): update dependency express to v5",
                "renovate[bot]",
            )
            is False
        )
        assert (
            indexer._is_significant_commit(
                "chore: automated release pipeline",
                "github-actions[bot]",
            )
            is False
        )

        # Too short (< 12 chars)
        assert indexer._is_significant_commit("fix typo", "Alice") is False

        # --- Should pass (return True) ---
        assert (
            indexer._is_significant_commit(
                "feat: add authentication module with OAuth2 support", "Alice"
            )
            is True
        )
        assert (
            indexer._is_significant_commit("fix: resolve race condition in worker queue", "Bob")
            is True
        )

        # Revert commits are now significant (high signal for risk/decisions)
        assert (
            indexer._is_significant_commit("revert: undo the last commit change", "Alice") is True
        )

        # Soft-skip rescued by decision-signal keyword
        assert (
            indexer._is_significant_commit("build: migrate from webpack to vite", "Alice") is True
        )
        assert (
            indexer._is_significant_commit("chore: deprecate legacy auth module", "Alice") is True
        )

        # Short but meaningful messages (>= 12 chars) now pass
        assert indexer._is_significant_commit("fix auth race", "Alice") is True


# ---------------------------------------------------------------------------
# 2. test_co_change_detection
# ---------------------------------------------------------------------------


class TestCoChangeDetection:
    """Files changed together are detected as co-change partners."""

    def test_co_change_detection(self) -> None:
        mock_repo = MagicMock()
        all_files = {"a.py", "b.py", "c.py"}

        # Simulate `git log --name-only --no-merges --format=%x00%ct` output.
        # 4 commits where a.py and b.py always change together.
        # c.py only changes in commit 0.
        # Timestamps are recent (within decay window) so weights stay high.
        import time

        now = int(time.time())
        raw_log = (
            f"\x00{now}\na.py\nb.py\nc.py\n"  # commit 0
            f"\x00{now - 86400}\na.py\nb.py\n"  # commit 1 (1 day ago)
            f"\x00{now - 172800}\na.py\nb.py\n"  # commit 2 (2 days ago)
            f"\x00{now - 259200}\na.py\nb.py\n"  # commit 3 (3 days ago)
        )
        mock_repo.git.log.return_value = raw_log

        result = compute_co_changes_and_entropy(mock_repo, all_files, commit_limit=500)

        # a.py <-> b.py should appear (co-changed 4 times)
        assert "a.py" in result.partners
        partner_paths = [p["file_path"] for p in result.partners["a.py"]]
        assert "b.py" in partner_paths

        assert "b.py" in result.partners
        partner_paths_b = [p["file_path"] for p in result.partners["b.py"]]
        assert "a.py" in partner_paths_b

        # Three of the four commits are the pair alone, so each contributes its
        # full weight; the three-file commit contributes half.
        co_count = next(p["co_change_count"] for p in result.partners["a.py"] if p["file_path"] == "b.py")
        assert 3.4 <= co_count <= 3.6

        # The plain count is undecayed and unsplit.
        entry_b = next(p for p in result.partners["a.py"] if p["file_path"] == "b.py")
        assert entry_b["frequency"] == 4
        assert entry_b["self_commits"] == 4
        assert entry_b["partner_commits"] == 4

        # Verify last_co_change date is present
        entry = next(p for p in result.partners["a.py"] if p["file_path"] == "b.py")
        assert "last_co_change" in entry
        assert entry["last_co_change"] is not None


# ---------------------------------------------------------------------------
# 3. test_hotspot_classification
# ---------------------------------------------------------------------------


class TestHotspotClassification:
    """Top 25% churn + activity marks a file as is_hotspot."""

    def test_hotspot_classification(self) -> None:
        indexer = GitIndexer("/tmp/repo")

        # Create 8 files: 6 with low churn, 2 with high churn.
        # The top 25% threshold = index 6 in sorted order (0-indexed).
        # Files with commit_count_90d > p75 AND > 0 should be hotspots.
        metadata_list = []
        for i in range(6):
            metadata_list.append(
                {
                    "file_path": f"low_{i}.py",
                    "commit_count_90d": 1,
                    "is_hotspot": False,
                }
            )
        # Two high-churn files
        metadata_list.append(
            {
                "file_path": "hot_a.py",
                "commit_count_90d": 50,
                "is_hotspot": False,
            }
        )
        metadata_list.append(
            {
                "file_path": "hot_b.py",
                "commit_count_90d": 40,
                "is_hotspot": False,
            }
        )

        indexer._compute_percentiles(metadata_list)

        # The two high-churn files should be hotspots
        hot_a = next(m for m in metadata_list if m["file_path"] == "hot_a.py")
        hot_b = next(m for m in metadata_list if m["file_path"] == "hot_b.py")
        assert hot_a["is_hotspot"] is True
        assert hot_b["is_hotspot"] is True

        # Low-churn files should NOT be hotspots
        for m in metadata_list:
            if m["file_path"].startswith("low_"):
                assert m["is_hotspot"] is False

        # All files should have churn_percentile set
        for m in metadata_list:
            assert "churn_percentile" in m
            assert 0.0 <= m["churn_percentile"] <= 1.0


class TestHotspotAbsoluteFloors:
    """Issue #361: top-quartile percentile alone must not flag a hotspot on
    a quiet repo — the file also needs absolute recent activity."""

    @staticmethod
    def _quiet_repo(active_meta: dict) -> list[dict]:
        """9 dormant files + the file under test → it always tops the
        percentile ranking, isolating the absolute floors."""
        from repowise.core.ingestion.git_indexer.enrich import compute_percentiles

        metadata_list = [
            {
                "file_path": f"dormant_{i}.py",
                "commit_count_90d": 0,
                "temporal_hotspot_score": 0.0,
                "is_hotspot": False,
            }
            for i in range(9)
        ]
        metadata_list.append({"is_hotspot": False, **active_meta})
        compute_percentiles(metadata_list)
        return metadata_list

    def test_single_drive_by_commit_is_not_a_hotspot(self) -> None:
        """The issue's exact failure mode: one maintenance commit on an
        otherwise-quiet repo made the file a top-quartile 'hotspot'."""
        metas = self._quiet_repo(
            {"file_path": "touched.py", "commit_count_90d": 1, "temporal_hotspot_score": 0.2}
        )
        touched = next(m for m in metas if m["file_path"] == "touched.py")
        assert touched["churn_percentile"] >= 0.75  # top quartile, as before
        assert touched["is_hotspot"] is False  # but floors hold it back

    def test_repeated_trivial_commits_are_not_a_hotspot(self) -> None:
        """3 one-line maintenance commits clear the count floor but not the
        decayed-churn floor."""
        metas = self._quiet_repo(
            {"file_path": "config.py", "commit_count_90d": 3, "temporal_hotspot_score": 0.03}
        )
        cfg = next(m for m in metas if m["file_path"] == "config.py")
        assert cfg["is_hotspot"] is False

    def test_real_activity_is_a_hotspot(self) -> None:
        """Repeated commits moving real lines clear both floors."""
        metas = self._quiet_repo(
            {"file_path": "core.py", "commit_count_90d": 4, "temporal_hotspot_score": 1.2}
        )
        core = next(m for m in metas if m["file_path"] == "core.py")
        assert core["is_hotspot"] is True

    def test_high_commit_volume_escape_hatch(self) -> None:
        """8+ commits in 90d is hotspot-grade even with no line counts
        (binary files / missing numstat)."""
        metas = self._quiet_repo(
            {"file_path": "assets.bin", "commit_count_90d": 9, "temporal_hotspot_score": 0.0}
        )
        assets = next(m for m in metas if m["file_path"] == "assets.bin")
        assert assets["is_hotspot"] is True

    def test_percentiles_parity_with_sql_percent_rank(self) -> None:
        """N=5 percentiles mirror SQL PERCENT_RANK() exactly: [0.0, 0.25, 0.50, 0.75, 1.00]."""
        from repowise.core.ingestion.git_indexer.enrich import compute_percentiles

        metas = [
            {
                "file_path": f"f{i}.py",
                "temporal_hotspot_score": float(i * 10),
                "commit_count_90d": 10,
                "lines": 100,
            }
            for i in range(1, 6)
        ]
        compute_percentiles(metas)
        pcts = [m["churn_percentile"] for m in metas]
        assert pcts == [0.0, 0.25, 0.50, 0.75, 1.00]
        # f4 and f5 are >= 0.75 and clear floors
        assert metas[0].get("is_hotspot", False) is False
        assert metas[1].get("is_hotspot", False) is False
        assert metas[2].get("is_hotspot", False) is False
        assert metas[3].get("is_hotspot", False) is True
        assert metas[4].get("is_hotspot", False) is True

    def test_percentiles_tie_breaking_shared_rank(self) -> None:
        """Ties share the same rank and hotspot classification instead of being arbitrarily split."""
        from repowise.core.ingestion.git_indexer.enrich import compute_percentiles

        metas = [
            {"file_path": "quiet.py", "temporal_hotspot_score": 1.0, "commit_count_90d": 2, "lines": 50},
            {"file_path": "tied_a.py", "temporal_hotspot_score": 50.0, "commit_count_90d": 12, "lines": 100},
            {"file_path": "tied_b.py", "temporal_hotspot_score": 50.0, "commit_count_90d": 12, "lines": 100},
            {"file_path": "tied_c.py", "temporal_hotspot_score": 50.0, "commit_count_90d": 12, "lines": 100},
        ]
        compute_percentiles(metas)
        assert metas[0]["churn_percentile"] == 0.0
        # All three tied items have exactly 1 file scoring strictly lower out of 3 possible: 1 / 3 = 0.333...
        assert metas[1]["churn_percentile"] == pytest.approx(1 / 3)
        assert metas[2]["churn_percentile"] == pytest.approx(1 / 3)
        assert metas[3]["churn_percentile"] == pytest.approx(1 / 3)
        # Hotspot status is identical for all three
        assert metas[1].get("is_hotspot", False) == metas[2].get("is_hotspot", False) == metas[3].get("is_hotspot", False)


class TestCountActiveContributors:
    """count_active_contributors derives the repo's 90-day team size from
    per-author last_commit_ts in top_authors_json."""

    @staticmethod
    def _meta(*authors: tuple[str, int]) -> dict:
        import json as _json

        return {
            "top_authors_json": _json.dumps(
                [
                    {"name": n, "email": f"{n}@x", "commit_count": 5, "last_commit_ts": ts}
                    for n, ts in authors
                ]
            )
        }

    def test_counts_distinct_recent_authors(self) -> None:
        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        anchor = 1_700_000_000
        old = anchor - 200 * 86400  # well outside the 90d window
        metas = [
            self._meta(("Alice", anchor), ("Bob", anchor - 86400)),
            self._meta(("Alice", anchor - 5 * 86400), ("Carol", old)),
        ]
        assert count_active_contributors(metas) == 2  # Alice + Bob; Carol aged out

    def test_bots_are_excluded(self) -> None:
        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        anchor = 1_700_000_000
        metas = [self._meta(("Alice", anchor), ("dependabot[bot]", anchor))]
        assert count_active_contributors(metas) == 1

    def test_unknown_when_no_timestamps(self) -> None:
        """Indexes predating per-author last_commit_ts must yield None
        (unknown), never a phantom team size of 0."""
        import json as _json

        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        metas = [
            {
                "top_authors_json": _json.dumps(
                    [{"name": "Alice", "email": "a@x", "commit_count": 7}]
                )
            }
        ]
        assert count_active_contributors(metas) is None
        assert count_active_contributors([]) is None

    def test_window_anchors_to_most_recent_author(self) -> None:
        """Anchored to the repo's own most recent activity, not wall clock —
        a historical checkout still gets a correct window."""
        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        anchor = 900_000_000  # ancient wall-clock-wise; irrelevant
        metas = [self._meta(("Alice", anchor), ("Bob", anchor - 30 * 86400))]
        assert count_active_contributors(metas) == 2

    @pytest.mark.parametrize(
        ("authors", "expected"),
        [
            pytest.param(
                [("Alice Smith", "alice@example.com"), ("alice", "alice@example.com")],
                1,
                id="same-email-aliases",
            ),
            pytest.param(
                [("Alex", "first@example.com"), ("Alex", "second@example.com")],
                2,
                id="same-name-distinct-emails",
            ),
            pytest.param(
                [
                    ("Alice", "123+alice@users.noreply.github.com"),
                    ("alice", "alice@users.noreply.github.com"),
                ],
                1,
                id="canonical-noreply-email",
            ),
            pytest.param([("Alice", None), (" Alice ", None)], 1, id="name-fallback-whitespace"),
            pytest.param([("Alice", None), ("alice", None)], 1, id="name-fallback-case-insensitive"),
            pytest.param([("", "alice@example.com")], 1, id="email-without-name"),
            pytest.param([("", None)], None, id="missing-identity"),
        ],
    )
    def test_counts_canonical_identities(
        self, authors: list[tuple[str, str | None]], expected: int | None
    ) -> None:
        import json

        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        metas = [{
            "top_authors_json": json.dumps([
                {"name": name, "email": email, "last_commit_ts": 1_700_000_000}
                for name, email in authors
            ])
        }]
        assert count_active_contributors(metas) == expected

    def test_identity_keeps_latest_timestamp_across_files(self) -> None:
        import json

        from repowise.core.ingestion.git_indexer.enrich import count_active_contributors

        anchor = 1_700_000_000
        cutoff = anchor - 30 * 86400
        metas = [
            {"top_authors_json": json.dumps([
                {"name": "Alice", "email": "alice@example.com", "last_commit_ts": anchor},
                {"name": "Bob", "email": "bob@example.com", "last_commit_ts": cutoff},
            ])},
            {"top_authors_json": json.dumps([
                {"name": "alice", "email": "alice@example.com", "last_commit_ts": cutoff - 1},
                {"name": "Carol", "email": "carol@example.com", "last_commit_ts": cutoff - 1},
            ])},
        ]
        assert count_active_contributors(metas, window_days=30) == 2


# ---------------------------------------------------------------------------
# 4. test_stable_classification
# ---------------------------------------------------------------------------


class TestStableClassification:
    """>10 total commits, 0 in last 90 days = is_stable."""

    def test_stable_classification(self) -> None:
        indexer = GitIndexer("/tmp/repo")

        mock_repo = MagicMock()

        # Build 15 commits all older than 90 days.
        # _index_file now uses repo.git.log with NUL-delimited format:
        # \x00<sha>\x1f<author>\x1f<email>\x1f<committer>\x1f<committer_email>\x1f<unix_ts>\x1f<parents>\x1f<subject>\x1f<body>
        old_date = datetime.now(UTC) - timedelta(days=180)
        log_lines = []
        for i in range(15):
            ts = int((old_date - timedelta(days=i)).timestamp())
            log_lines.append(
                f"\x00sha{i:04d}\x1fAlice\x1falice@example.com\x1fAlice\x1falice@example.com\x1f{ts}\x1f{_iso(ts)}\x1f\x1ffeat: old commit {i}\x1f"
            )
        mock_repo.git.log.return_value = "\n".join(log_lines)
        # HEAD moved on today in another file; this one sat idle.
        mock_repo.head.commit.committed_date = int(datetime.now(UTC).timestamp())

        meta = indexer._index_file("stable_file.py", mock_repo)

        assert meta["commit_count_total"] == 15
        assert meta["commit_count_90d"] == 0
        assert meta["is_stable"] is True

    def test_top_authors_carry_per_author_timestamps(self) -> None:
        """Each top-author entry records that author's own first/last commit ts
        so the owner aggregator doesn't credit one author for another's commit."""
        import json

        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        base = datetime.now(UTC) - timedelta(days=200)
        # Alice: days 0 and 5 (older). Bob: day 40 (most recent on this file).
        specs = [
            ("Alice", "alice@example.com", base),
            ("Alice", "alice@example.com", base + timedelta(days=5)),
            ("Bob", "bob@example.com", base + timedelta(days=40)),
        ]
        log_lines = []
        for i, (name, email, when) in enumerate(specs):
            ts = int(when.timestamp())
            log_lines.append(
                f"\x00sha{i:04d}\x1f{name}\x1f{email}\x1f{name}\x1f{email}\x1f{ts}\x1f{_iso(ts)}\x1f\x1ffeat: c{i}\x1f"
            )
        mock_repo.git.log.return_value = "\n".join(log_lines)

        meta = indexer._index_file("shared.py", mock_repo)
        authors = {a["name"]: a for a in json.loads(meta["top_authors_json"])}

        alice_last = int((base + timedelta(days=5)).timestamp())
        bob_last = int((base + timedelta(days=40)).timestamp())
        assert authors["Alice"]["last_commit_ts"] == alice_last
        assert authors["Alice"]["first_commit_ts"] == int(base.timestamp())
        # Alice's last must NOT be bumped to Bob's later commit on the same file.
        assert authors["Alice"]["last_commit_ts"] < authors["Bob"]["last_commit_ts"]
        assert authors["Bob"]["last_commit_ts"] == bob_last

    def test_top_authors_carry_each_authors_own_recent_commit_count(self) -> None:
        """Each top-author entry records how many of ITS OWN commits on this
        file fall in the 90-day window, not the file's own window-wide count (#2862)."""
        import json

        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        now = datetime.now(UTC)
        # A bare MagicMock resolves ``float(repo.head.commit.committed_date)``
        # to 1.0 (its default __float__), anchoring the 90-day window at the
        # epoch instead of raising and falling back to wall-clock "now" — so
        # the anchor must be set explicitly for the window to mean anything.
        mock_repo.head.commit.committed_date = int(now.timestamp())
        # Alice: one commit 200 days ago (outside the window) and one 10 days
        # ago (inside). Bob: one commit 150 days ago (outside) only.
        specs = [
            ("Alice", "alice@example.com", now - timedelta(days=200)),
            ("Alice", "alice@example.com", now - timedelta(days=10)),
            ("Bob", "bob@example.com", now - timedelta(days=150)),
        ]
        log_lines = []
        for i, (name, email, when) in enumerate(specs):
            ts = int(when.timestamp())
            log_lines.append(
                f"\x00sha{i:04d}\x1f{name}\x1f{email}\x1f{name}\x1f{email}\x1f{ts}\x1f{_iso(ts)}\x1f\x1ffeat: c{i}\x1f"
            )
        mock_repo.git.log.return_value = "\n".join(log_lines)

        meta = indexer._index_file("shared.py", mock_repo)
        authors = {a["name"]: a for a in json.loads(meta["top_authors_json"])}

        assert authors["Alice"]["commit_count"] == 2
        assert authors["Alice"]["recent_commit_count"] == 1
        assert authors["Bob"]["commit_count"] == 1
        assert authors["Bob"]["recent_commit_count"] == 0


class TestGitWindowAnchor:
    """Recency windows are anchored to the indexed commit by default;
    REPOWISE_GIT_WINDOW_ANCHOR=now opts back into wall-clock time."""

    def _mock_repo_with_old_commits(self) -> tuple[MagicMock, datetime]:
        mock_repo = MagicMock()
        old_date = datetime.now(UTC) - timedelta(days=180)
        log_lines = []
        for i in range(15):
            ts = int((old_date - timedelta(days=i)).timestamp())
            log_lines.append(
                f"\x00sha{i:04d}\x1fAlice\x1falice@example.com\x1fAlice\x1falice@example.com\x1f{ts}\x1f{_iso(ts)}\x1f\x1ffeat: old {i}\x1f"
            )
        mock_repo.git.log.return_value = "\n".join(log_lines)
        # HEAD tip = the newest of the (old) batch.
        mock_repo.head.commit.committed_date = int(old_date.timestamp())
        return mock_repo, old_date

    def test_wall_clock_opt_in(self, monkeypatch) -> None:
        monkeypatch.setenv("REPOWISE_GIT_WINDOW_ANCHOR", "now")
        indexer = GitIndexer("/tmp/repo")
        mock_repo, _ = self._mock_repo_with_old_commits()
        meta = indexer._index_file("f.py", mock_repo)
        # 180-day-old commits are outside a now()-anchored 90d window.
        assert meta["commit_count_90d"] == 0

    @pytest.mark.parametrize("value", [None, "head"])
    def test_anchor_to_head_commit(self, monkeypatch, value) -> None:
        if value is None:
            monkeypatch.delenv("REPOWISE_GIT_WINDOW_ANCHOR", raising=False)
        else:
            monkeypatch.setenv("REPOWISE_GIT_WINDOW_ANCHOR", value)
        indexer = GitIndexer("/tmp/repo")
        mock_repo, _ = self._mock_repo_with_old_commits()
        meta = indexer._index_file("f.py", mock_repo)
        # Anchored to the latest commit, all 15 fall within its preceding 90d.
        assert meta["commit_count_90d"] == 15


class TestFixCommitClassifier:
    """``is_fix_commit`` must agree with the benchmark's
    ``lib/defect_counter.find_fix_commits`` keyword rule (product == benchmark),
    including verb inflections ("fixed", "fixes", "fixing") and compounds
    ("hotfix", "bugfix")."""

    def test_include_patterns_match(self) -> None:
        from repowise.core.ingestion.git_indexer._constants import is_fix_commit

        assert is_fix_commit("fix: null deref in parser")
        assert is_fix_commit("Resolve crash on empty input")
        assert is_fix_commit("patch the off-by-one")
        assert is_fix_commit("closes #123")
        assert is_fix_commit("fixes #99 regression")
        assert is_fix_commit("squash a nasty bug")
        assert is_fix_commit("Fixed #36012 -- Made QuerySet.update() respect ...")
        assert is_fix_commit("Fixes crash when config is empty")
        assert is_fix_commit("Fixing race in worker shutdown")
        assert is_fix_commit("Fixed a crash in the pager")
        assert is_fix_commit("hotfix: restore login")
        assert is_fix_commit("bugfix: off-by-one in pager")

    def test_exclude_overrides_include(self) -> None:
        from repowise.core.ingestion.git_indexer._constants import is_fix_commit

        # "fix" present, but excluded keyword wins (matches the bench's order).
        assert not is_fix_commit("fix lint")
        assert not is_fix_commit("fix formatting in docs")
        assert not is_fix_commit("Merge fix branch")
        assert not is_fix_commit("bump deps to fix CVE")
        assert not is_fix_commit("fix a typo")
        assert not is_fix_commit("Fixed typo in docs")
        assert not is_fix_commit("Fixes lint")
        assert not is_fix_commit("Fixing formatting in docs")

    def test_non_fixes_silent(self) -> None:
        from repowise.core.ingestion.git_indexer._constants import is_fix_commit

        assert not is_fix_commit("feat: add new endpoint")
        assert not is_fix_commit("refactor the walker")
        assert not is_fix_commit("affixed the label")
        assert not is_fix_commit("fixture update")
        assert not is_fix_commit("prefix with namespace")
        assert not is_fix_commit("postfix expression")
        assert not is_fix_commit("prefixed #123")
        assert not is_fix_commit("affixed #123")
        assert not is_fix_commit("")


class TestPriorDefectCount:
    """``compute_prior_defects`` walks a dedicated windowed ``prior_sha..HEAD``
    git-log pass (NOT the depth-capped commit index), classifies fixes with the
    shared keyword rule, and attributes each fix to every indexable file it
    touched — mirroring the defect benchmark's prior-defects baseline."""

    @staticmethod
    def _code_diff(paths: list[str]) -> str:
        """A ``-U0`` patch that changes real code in each of *paths*."""
        return "".join(
            f"diff --git a/{p} b/{p}\n--- a/{p}\n+++ b/{p}\n"
            f"@@ -10 +10 @@\n-    return None\n+    return value\n"
            for p in paths
        )

    def _mock_repo(
        self,
        records: list[tuple[str, list[str]]],
        diffs: dict[int, str] | None = None,
    ) -> MagicMock:
        """records: list of (subject, [touched paths]).

        Builds the ``--name-only`` log output and routes the three ``git log``
        shapes the pass issues: prior_sha resolution, the windowed walk, and the
        batched ``--no-walk --patch`` shape pass. *diffs* overrides the patch for
        a record by index; the default is a plain code change, so a commit that
        the subject rule matches also classifies as ``code_fix``.

        The record shape mirrors the real format exactly, terminator included:
        this fixture stands in for git, so a format it does not emit is a test
        that passes on output git would never produce. Each record carries a
        one-line commit body, because a body is the field the terminator exists
        to separate from the path block.
        """
        mock_repo = MagicMock()
        mock_repo.head.commit.hexsha = "HEADSHA"
        chunks = []
        patches = {}
        for i, (subject, paths) in enumerate(records):
            sha = f"{i:040d}"
            path_block = "\n".join(paths)
            chunks.append(
                f"\x00{sha}\x1f{1_700_000_000 - i}\x1f{subject}"
                f"\x1fwhy commit {i} happened\x02\n{path_block}"
            )
            patches[sha] = (diffs or {}).get(i, self._code_diff(paths))
        log_out = "\n".join(chunks)

        def _log(*args, **kwargs):
            # prior_sha resolution carries --before / -1; the shape pass carries
            # --no-walk; the windowed walk carries --name-only. Route on that.
            if any(str(a).startswith("--before") for a in args):
                return "PRIORSHA"
            if "--no-walk" in args:
                shas = [a for a in args if len(str(a)) == 40]
                return "\n".join(f"\x00{sha}\n{patches[sha]}" for sha in shas)
            return log_out

        mock_repo.git.log.side_effect = _log
        return mock_repo

    def test_counts_and_attributes_fixes(self) -> None:
        from repowise.core.ingestion.git_indexer.prior_defects import (
            compute_prior_defects,
        )

        repo = self._mock_repo(
            [
                ("fix: crash on empty config", ["src/app.py", "src/util.py"]),
                ("resolve race in scheduler", ["src/app.py"]),
                ("feat: add flag", ["src/app.py"]),  # not a fix
                ("fix lint", ["src/app.py"]),  # excluded keyword
            ]
        )
        result = compute_prior_defects(
            repo, {"src/app.py", "src/util.py"}, as_of_ts=1_700_000_000.0
        )
        assert result.counts == {"src/app.py": 2, "src/util.py": 1}
        assert result.raw_counts == {"src/app.py": 2, "src/util.py": 1}

    def test_ignores_non_indexable_paths(self) -> None:
        from repowise.core.ingestion.git_indexer.prior_defects import (
            compute_prior_defects,
        )

        repo = self._mock_repo(
            [
                ("fix: bug", ["src/app.py", "docs/readme.md"]),
            ]
        )
        result = compute_prior_defects(repo, {"src/app.py"}, as_of_ts=1_700_000_000.0)
        assert result.counts == {"src/app.py": 1}

    def test_zero_when_no_fixes(self) -> None:
        from repowise.core.ingestion.git_indexer.prior_defects import (
            compute_prior_defects,
        )

        repo = self._mock_repo(
            [
                ("feat: add thing", ["src/app.py"]),
                ("docs: update readme", ["src/app.py"]),
            ]
        )
        result = compute_prior_defects(repo, {"src/app.py"}, as_of_ts=1_700_000_000.0)
        assert result.counts == {}
        assert result.raw_counts == {}

    def test_non_code_fixes_are_filtered_but_still_counted_raw(self) -> None:
        """A docstring-only "fix" stops incrementing the biomarker's count.

        The raw total keeps it, so the noise a repo carries stays inspectable
        instead of silently disappearing from the signal.
        """
        from repowise.core.ingestion.git_indexer.prior_defects import (
            compute_prior_defects,
        )

        repo = self._mock_repo(
            [
                ("fix: real crash", ["src/app.py"]),
                ("fix: wording in the module docstring", ["src/app.py"]),
            ],
            diffs={
                1: (
                    "diff --git a/src/app.py b/src/app.py\n"
                    "--- a/src/app.py\n+++ b/src/app.py\n"
                    "@@ -3 +3 @@\n"
                    "-    # returns the parsed thing\n"
                    "+    # returns the parsed value\n"
                )
            },
        )
        result = compute_prior_defects(repo, {"src/app.py"}, as_of_ts=1_700_000_000.0)
        assert result.counts == {"src/app.py": 1}
        assert result.raw_counts == {"src/app.py": 2}

    def test_unreadable_diff_counts_the_fix(self) -> None:
        """A failed shape pass falls back to the raw behaviour, never to zero."""
        from repowise.core.ingestion.git_indexer.prior_defects import (
            compute_prior_defects,
        )

        repo = self._mock_repo([("fix: crash", ["src/app.py"])])

        def _log(*args, **kwargs):
            if any(str(a).startswith("--before") for a in args):
                return "PRIORSHA"
            if "--no-walk" in args:
                raise RuntimeError("git exploded")
            return "\x00" + "0" * 40 + "\x1f1700000000\x1ffix: crash\x1fwhy\x02\nsrc/app.py"

        repo.git.log.side_effect = _log
        result = compute_prior_defects(repo, {"src/app.py"}, as_of_ts=1_700_000_000.0)
        assert result.counts == {"src/app.py": 1}


# ---------------------------------------------------------------------------
# 4b. test_numstat_parsing
# ---------------------------------------------------------------------------


class TestNumstatParsing:
    """Validate the single-git-log numstat parser only counts the target file."""

    def _build_log_output(self, file_path: str, entries: list[dict]) -> str:
        """Build a mock git log --numstat output string.

        Each entry: {sha, author, email, ts, parents, subject, body, numstat_lines}
        where numstat_lines is a list of (added, deleted, path) tuples.

        The trailing ``\\x1f%b`` field mirrors the real log format — git always
        emits the body field (empty when the commit has no body), so the parser
        keys off the 7th field separator.
        """
        lines = []
        for e in entries:
            header = (
                f"\x00{e['sha']}\x1f{e.get('author', 'Dev')}"
                f"\x1f{e.get('email', 'dev@x.com')}"
                f"\x1f{e.get('committer', e.get('author', 'Dev'))}"
                f"\x1f{e.get('committer_email', e.get('email', 'dev@x.com'))}"
                f"\x1f{e['ts']}"
                f"\x1f{datetime.fromtimestamp(int(e['ts']), UTC).isoformat()}"
                f"\x1f{e.get('parents', '')}"
                f"\x1f{e.get('subject', 'some commit')}"
                f"\x1f{e.get('body', '')}"
            )
            lines.append(header)
            for added, deleted, path in e.get("numstat_lines", []):
                lines.append(f"{added}\t{deleted}\t{path}")
            lines.append("")  # blank line between commits (git does this)
        return "\n".join(lines)

    def test_only_target_file_counted(self) -> None:
        """Churn stats must only include the target file, not other files in the same commit."""
        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        now = datetime.now(UTC)
        recent_ts = int((now - timedelta(days=5)).timestamp())

        raw = self._build_log_output(
            "src/app.py",
            [
                {
                    "sha": "aaa11111",
                    "ts": recent_ts,
                    "subject": "feat: big change",
                    "numstat_lines": [
                        ("100", "50", "src/app.py"),  # target: should count
                        ("500", "300", "src/other.py"),  # not target: must NOT count
                        ("200", "100", "src/utils.py"),  # not target: must NOT count
                    ],
                },
            ],
        )
        mock_repo.git.log.return_value = raw

        meta = indexer._index_file("src/app.py", mock_repo)

        assert meta["lines_added_90d"] == 100
        assert meta["lines_deleted_90d"] == 50
        assert meta["avg_commit_size"] == 150.0  # (100+50)/1

    def test_binary_file_stats_ignored(self) -> None:
        """Binary files emit '-' for added/deleted — should contribute 0."""
        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        recent_ts = int((datetime.now(UTC) - timedelta(days=5)).timestamp())

        raw = self._build_log_output(
            "icon.png",
            [
                {
                    "sha": "bbb22222",
                    "ts": recent_ts,
                    "subject": "feat: add icon",
                    "numstat_lines": [
                        ("-", "-", "icon.png"),
                    ],
                },
            ],
        )
        mock_repo.git.log.return_value = raw

        meta = indexer._index_file("icon.png", mock_repo)

        assert meta["lines_added_90d"] == 0
        assert meta["lines_deleted_90d"] == 0

    def test_empty_output_returns_defaults(self) -> None:
        """Empty git log output returns default meta without errors."""
        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = ""

        meta = indexer._index_file("new_file.py", mock_repo)

        assert meta["commit_count_total"] == 0
        assert meta["lines_added_90d"] == 0

    def test_malformed_header_skipped(self) -> None:
        """Lines with fewer than 6 fields are gracefully skipped."""
        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        recent_ts = int((datetime.now(UTC) - timedelta(days=5)).timestamp())
        # First record is malformed (only 3 fields), second is valid
        raw = (
            f"\x00badsha\x1fAlice\x1falice@x.com\n"  # only 3 fields
            f"\x00goodsha\x1fBob\x1fbob@x.com\x1fBob\x1fbob@x.com\x1f{recent_ts}\x1f{_iso(recent_ts)}\x1f\x1ffeat: valid commit\x1f\n"
            f"10\t5\ttest.py\n"
        )
        mock_repo.git.log.return_value = raw

        meta = indexer._index_file("test.py", mock_repo)

        assert meta["commit_count_total"] == 1
        assert meta["lines_added_90d"] == 10

    def test_merge_commit_detected(self) -> None:
        """Commits with multiple parent SHAs are flagged as merge commits."""
        indexer = GitIndexer("/tmp/repo")
        mock_repo = MagicMock()

        recent_ts = int((datetime.now(UTC) - timedelta(days=5)).timestamp())
        raw = (
            f"\x00sha1\x1fAlice\x1fa@x.com\x1fAlice\x1fa@x.com\x1f{recent_ts}"
            f"\x1f{_iso(recent_ts)}\x1fparent1 parent2\x1fMerge branch main\x1f\n"
            f"5\t2\tmerged.py\n"
        )
        mock_repo.git.log.return_value = raw

        meta = indexer._index_file("merged.py", mock_repo)

        assert meta["merge_commit_count_90d"] == 1

    def test_rename_tracking_with_follow(self) -> None:
        """When follow_renames=True, numstat lines with old paths are counted."""
        indexer = GitIndexer("/tmp/repo", follow_renames=True)
        mock_repo = MagicMock()

        recent_ts = int((datetime.now(UTC) - timedelta(days=5)).timestamp())
        old_ts = int((datetime.now(UTC) - timedelta(days=30)).timestamp())

        # Simulates --follow output: recent commit uses new name,
        # older commit uses rename notation, oldest uses old name.
        raw = (
            f"\x00sha1\x1fAlice\x1fa@x.com\x1fAlice\x1fa@x.com\x1f{recent_ts}\x1f{_iso(recent_ts)}\x1f\x1ffeat: update\x1f\n"
            f"10\t3\tsrc/new_name.py\n"
            f"\n"
            f"\x00sha2\x1fAlice\x1fa@x.com\x1fAlice\x1fa@x.com\x1f{old_ts}\x1f{_iso(old_ts)}\x1f\x1frename file\x1f\n"
            f"0\t0\t{{src/old_name.py => src/new_name.py}}\n"
            f"\n"
            f"\x00sha3\x1fAlice\x1fa@x.com\x1fAlice\x1fa@x.com\x1f{old_ts - 86400}\x1f{_iso(old_ts - 86400)}\x1f\x1ffeat: old work\x1f\n"
            f"20\t5\tsrc/old_name.py\n"
        )
        mock_repo.git.log.return_value = raw

        meta = indexer._index_file("src/new_name.py", mock_repo)

        assert meta["commit_count_total"] == 3
        # Both the new-name and old-name stats should be counted
        assert meta["lines_added_90d"] == 10 + 20  # sha1 + sha3
        assert meta["lines_deleted_90d"] == 3 + 5


# ---------------------------------------------------------------------------
# 5. test_git_unavailable_graceful
# ---------------------------------------------------------------------------


class TestGitUnavailableGraceful:
    """When git is unavailable, index_repo returns empty metadata without crashing."""

    @pytest.mark.asyncio
    async def test_git_unavailable_graceful(self) -> None:
        indexer = GitIndexer("/nonexistent/path")

        # Patch _get_repo to return None (simulating git unavailable)
        with patch.object(indexer, "_get_repo", return_value=None):
            summary, metadata = await indexer.index_repo("test-repo-id")

        assert summary.files_indexed == 0
        assert summary.hotspots == 0
        assert summary.stable_files == 0
        assert metadata == []

    @pytest.mark.asyncio
    async def test_partial_clone_skips_history_without_touching_objects(self) -> None:
        """A promisor clone must not turn local indexing into a network fetch."""
        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = [
            "remote.origin.promisor true",
            "blob:none",
        ]
        on_start = MagicMock()
        on_warning = MagicMock()

        with (
            patch.object(indexer, "_get_repo", return_value=repo),
            patch.object(indexer, "_get_tracked_files") as get_tracked_files,
        ):
            summary, metadata = await indexer.index_repo(
                "test-repo-id",
                on_start=on_start,
                on_warning=on_warning,
            )

        assert summary.files_indexed == 0
        assert metadata == []
        on_start.assert_called_once_with(0)
        on_warning.assert_called_once()
        assert "partial clone" in on_warning.call_args.args[0]
        assert "blob:none" in on_warning.call_args.args[0]
        get_tracked_files.assert_not_called()
        repo.git.log.assert_not_called()
        repo.close.assert_called_once()

    @pytest.mark.asyncio
    async def test_partial_clone_skips_incremental_file_history(self) -> None:
        """Incremental updates must not re-enter the blob-dependent walk."""
        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = [
            "remote.origin.promisor true",
            "blob:none",
        ]
        on_warning = MagicMock()

        with patch.object(indexer, "_get_repo", return_value=repo):
            metadata = await indexer.index_changed_files(
                ["changed.py"],
                on_warning=on_warning,
            )

        assert metadata == []
        on_warning.assert_called_once()
        assert "partial clone" in on_warning.call_args.args[0]
        repo.git.log.assert_not_called()
        repo.close.assert_called_once()

    def test_partial_clone_skips_incremental_commit_capture(self) -> None:
        """Standalone commit capture must obey the same no-fetch invariant."""
        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = [
            "remote.origin.promisor true",
            "blob:none",
        ]

        with patch.object(indexer, "_get_repo", return_value=repo):
            rows = indexer.capture_new_commit_rows()

        assert rows == []
        repo.git.log.assert_not_called()
        repo.close.assert_called_once()

    @pytest.mark.parametrize("promisor_value", ["true", "1", "yes", "on"])
    def test_partial_clone_accepts_git_boolean_aliases(self, promisor_value: str) -> None:
        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = [
            f"remote.origin.promisor {promisor_value}",
            "blob:none",
        ]

        assert indexer._partial_clone_filter(repo) == "blob:none"

    def test_non_promisor_clone_keeps_history_enabled(self) -> None:
        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = RuntimeError("no matching config")

        assert indexer._partial_clone_filter(repo) is None


# ---------------------------------------------------------------------------
# 6. test_co_change_below_threshold_skipped
# ---------------------------------------------------------------------------


class TestCoChangeBelowThresholdSkipped:
    """A pair is kept on shared commits, not on the decayed weight."""

    def test_an_old_pair_survives_where_a_weight_cutoff_would_drop_it(self) -> None:
        """Three co-changes buried deep in the history decay to a weight under
        any useful cutoff, but they are still three co-changes and the pair is
        real. Deep in COMMITS, not in days: the pair weight decays on the walk
        position, which is the only clock this measure uses."""
        mock_repo = MagicMock()
        import time

        now = int(time.time())
        # 2,000 unrelated commits ahead of the pair, so it sits four
        # commit-tau deep in the walk.
        blocks = [f"\x00{now - i}\nnoise_a.py\nnoise_b.py\n" for i in range(2000)]
        blocks += [f"\x00{now - 2000 - i}\np.py\nq.py\n" for i in range(3)]
        mock_repo.git.log.return_value = "".join(blocks)

        result = compute_co_changes_and_entropy(
            mock_repo,
            {"p.py", "q.py", "noise_a.py", "noise_b.py"},
            commit_limit=5000,
        )

        (partner,) = result.partners["p.py"]
        assert partner["frequency"] == 3
        assert partner["co_change_count"] < 0.1

    def test_calendar_age_alone_does_not_decay_a_pair(self) -> None:
        """The regression the commit clock exists to stop. A repo whose whole
        indexed history is old is not a repo whose coupling is stale: under the
        calendar decay these three two-year-old commits weighed ~0.01, and
        under the commit clock they are the newest commits there are."""
        mock_repo = MagicMock()
        import time

        old = int(time.time()) - 730 * 86400
        mock_repo.git.log.return_value = "".join(
            f"\x00{old - i * 86400}\np.py\nq.py\n" for i in range(3)
        )

        result = compute_co_changes_and_entropy(
            mock_repo, {"p.py", "q.py"}, commit_limit=500
        )

        (partner,) = result.partners["p.py"]
        assert partner["co_change_count"] > 2.9
        # Breadth is measured over every partner, not the truncated list.
        assert result.partner_count["p.py"] == 1
        # Same quantity, stored to one more decimal place than the record.
        assert result.partner_mass["p.py"] == pytest.approx(
            partner["co_change_count"], abs=1e-4
        )


class TestCoChangeBreadth:
    """partner_count / partner_mass are measured before the storage cap."""

    def test_breadth_counts_past_the_partner_cap(self) -> None:
        import time

        from repowise.core.co_change import MAX_PARTNERS_PER_FILE

        peers = [f"peer_{i}.py" for i in range(MAX_PARTNERS_PER_FILE + 20)]
        all_files = {"hub.py", *peers}
        mock_repo = MagicMock()

        now = int(time.time())
        # Two commits per pair, so every pair clears MIN_CO_CHANGE_SUPPORT.
        blocks = []
        for i, peer in enumerate(peers):
            for rep in range(2):
                blocks.append(f"\x00{now - (i * 2 + rep)}\nhub.py\n{peer}\n")
        mock_repo.git.log.return_value = "".join(blocks)

        result = compute_co_changes_and_entropy(mock_repo, all_files, commit_limit=5000)

        # The stored list saturates at the cap; the count does not.
        assert len(result.partners["hub.py"]) == MAX_PARTNERS_PER_FILE
        assert result.partner_count["hub.py"] == len(peers)
        assert result.partner_mass["hub.py"] > sum(
            p["co_change_count"] for p in result.partners["hub.py"]
        )


# ---------------------------------------------------------------------------
# 6b. test_change_entropy
# ---------------------------------------------------------------------------


class TestChangeEntropy:
    """Hassan HCM: focused single-file commits → ~0 entropy; wide scattered
    commits → high entropy; commits above the file-set cap are excluded."""

    def test_change_entropy_focused_vs_scattered(self) -> None:
        import time

        from repowise.core.ingestion.git_indexer.co_change import (
            compute_co_changes_and_entropy,
        )

        scattered_peers = [f"peer_{i}.py" for i in range(9)]
        huge_peers = [f"huge_{i}.py" for i in range(34)]
        all_files = {"focused.py", "scattered.py", "bigcommit.py"}
        all_files.update(scattered_peers)
        all_files.update(huge_peers)

        now = int(time.time())
        blocks: list[str] = []
        # 3 focused commits: focused.py changes ALONE (|F| == 1 → log2(1) == 0).
        for i in range(3):
            blocks.append(f"\x00{now - i * 86400}\nfocused.py\n")
        # 3 scattered commits: scattered.py amid 9 peers (|F| == 10).
        for i in range(3):
            files = "\n".join(["scattered.py", *scattered_peers])
            blocks.append(f"\x00{now - i * 86400}\n{files}\n")
        # 1 mass-edit commit (|F| == 35 > 30): bigcommit.py must get NO entropy.
        big_files = "\n".join(["bigcommit.py", *huge_peers])
        blocks.append(f"\x00{now}\n{big_files}\n")

        mock_repo = MagicMock()
        mock_repo.git.log.return_value = "".join(blocks)

        entropy = compute_co_changes_and_entropy(
            mock_repo, all_files, commit_limit=2000
        )

        # Focused file changed alone → no entropy entry.
        assert entropy.entropy.get("focused.py", 0.0) == 0.0
        # Scattered file accrued positive entropy.
        assert entropy.entropy.get("scattered.py", 0.0) > 0.0
        # Mass-edit commit excluded → bigcommit.py gets nothing from it.
        assert entropy.entropy.get("bigcommit.py", 0.0) == 0.0
        # Scattered clearly dominates focused.
        assert entropy.entropy["scattered.py"] > entropy.entropy.get("focused.py", 0.0)

    def test_change_entropy_percentile_silent_when_all_zero(self) -> None:
        """ESSENTIAL-tier shape (no entropy on any file) → all pct stay 0.0."""
        from repowise.core.ingestion.git_indexer.enrich import compute_percentiles

        metadata_list = [
            {"file_path": f"f{i}.py", "commit_count_90d": 5, "change_entropy": 0.0}
            for i in range(5)
        ]
        compute_percentiles(metadata_list)
        for m in metadata_list:
            assert m["change_entropy_pct"] == 0.0

    def test_change_entropy_percentile_ranks_nonzero(self) -> None:
        """Only files with positive entropy are ranked; zero-entropy files stay 0.0."""
        from repowise.core.ingestion.git_indexer.enrich import compute_percentiles

        metadata_list = [
            {"file_path": "zero.py", "change_entropy": 0.0},
            {"file_path": "low.py", "change_entropy": 0.5},
            {"file_path": "mid.py", "change_entropy": 1.0},
            {"file_path": "high.py", "change_entropy": 2.0},
        ]
        compute_percentiles(metadata_list)
        pct = {m["file_path"]: m["change_entropy_pct"] for m in metadata_list}
        assert pct["zero.py"] == 0.0
        # Three nonzero files ranked 0, 1, 2 over n=3 → 0.0, 0.333, 0.667.
        assert pct["high.py"] > pct["mid.py"] > pct["low.py"]
        assert pct["high.py"] == pytest.approx(2 / 3)


# ---------------------------------------------------------------------------
# 7. test_blame_ownership_computed
# ---------------------------------------------------------------------------


class TestBlameOwnershipComputed:
    """Primary owner is set to the dominant author from git blame."""

    def test_blame_ownership_computed(self) -> None:
        indexer = GitIndexer("/tmp/repo")

        mock_repo = MagicMock()

        # Simulate blame output: Alice owns 80 lines, Bob owns 20 lines
        alice_commit = MagicMock()
        alice_commit.author.name = "Alice"
        alice_commit.author.email = "alice@example.com"

        bob_commit = MagicMock()
        bob_commit.author.name = "Bob"
        bob_commit.author.email = "bob@example.com"

        mock_repo.blame.return_value = [
            (alice_commit, ["line"] * 80),
            (bob_commit, ["line"] * 20),
        ]

        name, email, pct = indexer._get_blame_ownership("src/main.py", mock_repo)

        assert name == "Alice"
        assert email == "alice@example.com"
        assert pct == pytest.approx(0.8)


class TestExcludePatterns:
    def test_get_tracked_files_respects_exclude_patterns(self) -> None:
        indexer = GitIndexer("/tmp/fake", exclude_patterns=[".claude/", "tools/"])

        fake_repo = MagicMock()
        fake_repo.git.ls_files.return_value = (
            "src/main.py\n.claude/config.yml\ntools/build.sh\nsrc/utils.py"
        )

        result = indexer._get_tracked_files(fake_repo)
        assert result == ["src/main.py", "src/utils.py"]

    def test_get_tracked_files_no_exclude_patterns(self) -> None:
        indexer = GitIndexer("/tmp/fake")

        fake_repo = MagicMock()
        fake_repo.git.ls_files.return_value = "src/main.py\n.claude/config.yml"

        result = indexer._get_tracked_files(fake_repo)
        assert result == ["src/main.py", ".claude/config.yml"]


class TestCoChangeCommitWidth:
    """A pair's weight is split across the commit that produced it."""

    @staticmethod
    def _log(now: int, *commits: tuple[str, ...]) -> str:
        return "".join(
            f"\x00{now - i * 86400}\n" + "".join(f"{p}\n" for p in files)
            for i, files in enumerate(commits)
        )

    def test_a_wide_commit_is_weaker_evidence_than_a_narrow_one(self) -> None:
        """Both pairs share two commits. The pair seen alone is the real one."""
        import time

        now = int(time.time())
        wide = tuple(f"w{i}.py" for i in range(20))
        all_files = {"a.py", "b.py", *wide}
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(
            now,
            ("a.py", "b.py"),
            ("a.py", "b.py"),
            wide,
            wide,
        )

        result = compute_co_changes_and_entropy(
            mock_repo, all_files, commit_limit=500
        )

        narrow = next(p for p in result.partners["a.py"] if p["file_path"] == "b.py")
        broad = next(p for p in result.partners["w0.py"] if p["file_path"] == "w1.py")
        assert narrow["frequency"] == broad["frequency"] == 2
        assert narrow["co_change_count"] > broad["co_change_count"] * 10

    def test_per_file_partner_list_is_capped(self) -> None:
        import time

        from repowise.core.co_change import MAX_PARTNERS_PER_FILE

        now = int(time.time())
        others = tuple(f"f{i}.py" for i in range(MAX_PARTNERS_PER_FILE + 10))
        all_files = {"hub.py", *others}
        # Every partner shares two commits with the hub, so support alone
        # cannot trim the list.
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(
            now, ("hub.py", *others), ("hub.py", *others)
        )

        result = compute_co_changes_and_entropy(
            mock_repo, all_files, commit_limit=500
        )

        assert len(result.partners["hub.py"]) == MAX_PARTNERS_PER_FILE

    def test_partners_equal_after_rounding_come_strongest_first(self) -> None:
        """1.994018 and 1.994010 are both stored as 1.994: the exact weight orders them."""
        import time

        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(
            int(time.time()),
            ("hub.py", "stronger.py"),
            ("hub.py", "a_weaker.py"),
            ("hub.py", "a_weaker.py"),
            ("hub.py", "stronger.py"),
        )

        result = compute_co_changes_and_entropy(
            mock_repo, {"hub.py", "stronger.py", "a_weaker.py"}, commit_limit=500
        )

        hub = result.partners["hub.py"]
        assert {p["co_change_count"] for p in hub} == {1.994}
        assert [p["file_path"] for p in hub] == ["stronger.py", "a_weaker.py"]
        # The one reader sorts by the stored weight and keeps this order.
        assert [p.file_path for p in parse_partners(hub)] == ["stronger.py", "a_weaker.py"]

    def test_equal_weights_go_by_path_whatever_order_the_walk_met_them(self) -> None:
        import itertools

        paths = ["a.py", "b.py", "c.py", "d.py"]
        for met in itertools.permutations(paths):
            tally = _WalkTally(now_ts=0.0)
            for path in met:
                for ordinal in range(2):
                    tally.add_commit({"hub.py", path}, 0, ordinal)
            kept, _, _ = _strongest_partners(tally, max_partners=25)
            records = _partner_records(
                kept,
                tally.pair_support,
                tally.pair_focused,
                tally.pair_last_date,
                tally.file_commits,
            )
            assert [p["file_path"] for p in records["hub.py"]] == paths

    def test_partner_records_carry_each_side_own_commit_total(self) -> None:
        """The two totals differ, which is what makes confidence directional."""
        import time

        now = int(time.time())
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(
            now,
            ("readme.md", "bench.md"),
            ("readme.md", "bench.md"),
            ("readme.md", "other.md"),
            ("readme.md", "other.md"),
        )

        result = compute_co_changes_and_entropy(
            mock_repo, {"readme.md", "bench.md", "other.md"}, commit_limit=500
        )

        bench = next(p for p in result.partners["readme.md"] if p["file_path"] == "bench.md")
        assert bench["self_commits"] == 4
        assert bench["partner_commits"] == 2

    def test_a_files_solo_commits_count_toward_its_total(self) -> None:
        """Otherwise the denominator is "commits shared with someone", and a
        file that mostly changes alone reports full confidence in its partner.
        """
        import time

        now = int(time.time())
        shared = ("config.py", "loader.py")
        alone = ("config.py",)
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(now, shared, shared, *([alone] * 9))

        result = compute_co_changes_and_entropy(
            mock_repo, {"config.py", "loader.py"}, commit_limit=500
        )

        (partner,) = result.partners["config.py"]
        assert partner["frequency"] == 2
        assert partner["self_commits"] == 11  # 2 shared + 9 alone
        assert partner["partner_commits"] == 2

    def test_the_focused_count_leaves_out_sweep_commits(self) -> None:
        """A sweep is still a commit of every file it touches, and still a
        shared commit, but not one the focused count holds as evidence."""
        import time

        from repowise.core.ingestion.git_indexer._constants import (
            _MAX_FILES_PER_COMMIT_FOR_ENTROPY,
        )

        now = int(time.time())
        sweep = ("a.py", "b.py", *(f"s{i}.py" for i in range(_MAX_FILES_PER_COMMIT_FOR_ENTROPY)))
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(now, ("a.py", "b.py"), sweep, sweep)

        result = compute_co_changes_and_entropy(mock_repo, set(sweep), commit_limit=500)

        partner = next(p for p in result.partners["a.py"] if p["file_path"] == "b.py")
        assert partner["frequency"] == 3
        assert partner["focused_frequency"] == 1
        assert partner["self_commits"] == 3

    def test_the_sweep_cap_is_inclusive(self) -> None:
        """A commit of exactly the cap is focused; one file more is a sweep."""
        import time

        from repowise.core.ingestion.git_indexer._constants import (
            _MAX_FILES_PER_COMMIT_FOR_ENTROPY as CAP,
        )

        now = int(time.time())
        at_cap = ("a.py", "b.py", *(f"s{i}.py" for i in range(CAP - 2)))
        over_cap = (*at_cap, "extra.py")
        assert (len(at_cap), len(over_cap)) == (CAP, CAP + 1)
        mock_repo = MagicMock()
        mock_repo.git.log.return_value = self._log(now, at_cap, over_cap)

        result = compute_co_changes_and_entropy(mock_repo, set(over_cap), commit_limit=500)

        partner = next(p for p in result.partners["a.py"] if p["file_path"] == "b.py")
        assert partner["frequency"] == 2
        assert partner["focused_frequency"] == 1


# ---------------------------------------------------------------------------
# index_repo setup must not block the event loop
# ---------------------------------------------------------------------------


class TestIndexRepoDoesNotBlockLoop:
    """Git setup shares a loop with ingestion, so it has to run off-loop."""

    @pytest.mark.asyncio
    async def test_blocking_setup_does_not_stall_event_loop(self) -> None:
        import threading

        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = ["", ""]
        loop = asyncio.get_running_loop()
        loop_answered: list[bool] = []

        def slow_tracked_files(_repo: object) -> list[str]:
            # Stands in for ls-files plus the commit walk: it returns once the
            # loop has run a callback, which it cannot do if setup blocks it.
            answered = threading.Event()
            loop.call_soon_threadsafe(answered.set)
            loop_answered.append(answered.wait(timeout=10))
            return []

        with (
            patch.object(indexer, "_get_repo", return_value=repo),
            patch.object(indexer, "_skip_partial_clone_history", return_value=False),
            patch.object(indexer, "_get_tracked_files", side_effect=slow_tracked_files),
        ):
            summary, metadata = await indexer.index_repo("test-repo-id")

        assert loop_answered == [True], "the loop was blocked while git setup ran"
        assert summary.files_indexed == 0
        assert metadata == []

    @pytest.mark.asyncio
    async def test_on_start_runs_on_event_loop_thread(self) -> None:
        import threading

        indexer = GitIndexer("/tmp/repo")
        repo = MagicMock()
        repo.git.config.side_effect = ["remote.origin.promisor true", "blob:none"]
        seen: list[int] = []

        with patch.object(indexer, "_get_repo", return_value=repo):
            await indexer.index_repo(
                "test-repo-id", on_start=lambda _n: seen.append(threading.get_ident())
            )

        assert seen == [threading.get_ident()]

    @pytest.mark.asyncio
    async def test_full_index_on_real_repo_end_to_end(self, tmp_path) -> None:
        """The whole path (setup thread, per-file pass, summary) on a real repo."""
        import subprocess

        def git(*args: str) -> None:
            subprocess.run(
                ["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                cwd=tmp_path,
                check=True,
                capture_output=True,
            )

        git("init", "-q")
        (tmp_path / "a.py").write_text("print('a')\n")
        (tmp_path / "b.py").write_text("print('b')\n")
        git("add", ".")
        git("commit", "-q", "-m", "init")

        started: list[int] = []
        summary, metadata = await GitIndexer(str(tmp_path)).index_repo(
            "real-repo-id", on_start=started.append
        )

        assert started and started[0] >= 2
        assert summary.files_indexed >= 2
        assert {m["file_path"] for m in metadata} >= {"a.py", "b.py"}
