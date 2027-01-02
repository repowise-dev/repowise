"""Tests for GitHub noreply author-identity canonicalization.

Covers the identity chokepoints that split one person into several contributor
buckets: the shared ``canonicalize_author_email`` helper, the ``owner_key``
that keys the contributor directory, the commit-experience tally key, and the
per-file author-email selection in ``index_file``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import git
import pytest

from repowise.core.author_identity import identity_kind, is_bot, same_person_on_screen
from repowise.core.ingestion.git_indexer import (
    build_identity_resolver,
    canonicalize_author_email,
)
from repowise.core.ingestion.git_indexer.enrich import (
    count_active_contributors,
    is_significant_commit,
)
from repowise.core.ingestion.git_indexer.identity import author_identity_key
from repowise.core.ingestion.git_indexer.records import capture_repo_totals, count_people
from repowise.core.stats_highlights import build_people
from repowise.server.services.owner_profile import owner_key


class TestCanonicalizeAuthorEmail:
    def test_numeric_prefixed_noreply_folds_to_login(self) -> None:
        assert (
            canonicalize_author_email("12345+jane@users.noreply.github.com")
            == "jane@users.noreply.github.com"
        )

    def test_all_noreply_variants_of_one_login_share_a_key(self) -> None:
        # Old (no numeric id) and new (numeric id) forms, plus a re-issued id,
        # all collapse to the same canonical identity.
        variants = [
            "jane@users.noreply.github.com",
            "1+jane@users.noreply.github.com",
            "999999+jane@users.noreply.github.com",
            "12345+Jane@Users.NoReply.GitHub.Com",  # casing varies too
        ]
        keys = {canonicalize_author_email(v) for v in variants}
        assert keys == {"jane@users.noreply.github.com"}

    def test_different_logins_stay_distinct(self) -> None:
        assert canonicalize_author_email(
            "1+jane@users.noreply.github.com"
        ) != canonicalize_author_email("2+john@users.noreply.github.com")

    def test_real_email_is_lowercased_but_unchanged(self) -> None:
        assert canonicalize_author_email("Jane@Company.COM") == "jane@company.com"

    def test_github_system_author_is_not_folded_into_a_person(self) -> None:
        # noreply@github.com is the GitHub *system* author on some merge commits;
        # it must stay its own bucket, never merged onto a human login.
        assert canonicalize_author_email("noreply@github.com") == "noreply@github.com"

    def test_empty_and_none_pass_through(self) -> None:
        assert canonicalize_author_email("") == ""
        assert canonicalize_author_email(None) is None


class TestOwnerKey:
    def test_noreply_variants_key_to_one_contributor(self) -> None:
        a = owner_key("Jane", "12345+jane@users.noreply.github.com")
        b = owner_key("Jane", "jane@users.noreply.github.com")
        assert a == b == "jane@users.noreply.github.com"

    def test_name_fallback_when_no_email(self) -> None:
        assert owner_key("Jane Doe", None) == "name:Jane Doe"

    def test_real_email_preferred_and_lowercased(self) -> None:
        assert owner_key("Jane", "Jane@Company.com") == "jane@company.com"


class TestCommitExperienceKey:
    def test_noreply_variants_share_an_experience_tally(self) -> None:
        assert author_identity_key(
            "Jane", "1+jane@users.noreply.github.com"
        ) == author_identity_key("Jane", "999+jane@users.noreply.github.com")


class TestIdentityResolver:
    def test_same_name_real_and_noreply_collapse_to_the_real_email(self) -> None:
        # The DoD case: one real-email commit + one noreply commit, same display
        # name, spread across records -> a single contributor keyed on the real
        # email.
        resolve = build_identity_resolver(
            [
                ("Jane Doe", "jane@company.com"),
                ("Jane Doe", "12345+jane@users.noreply.github.com"),
            ]
        )
        assert resolve("Jane Doe", "jane@company.com") == "jane@company.com"
        assert resolve("Jane Doe", "12345+jane@users.noreply.github.com") == "jane@company.com"

    def test_noreply_only_person_keeps_the_noreply_identity(self) -> None:
        resolve = build_identity_resolver([("Ghost", "5+ghost@users.noreply.github.com")])
        assert (
            resolve("Ghost", "5+ghost@users.noreply.github.com") == "ghost@users.noreply.github.com"
        )

    def test_ambiguous_name_with_two_real_emails_is_not_folded(self) -> None:
        # A display name that maps to two different real emails is left split —
        # we can't safely guess which the noreply commit belongs to.
        resolve = build_identity_resolver(
            [
                ("Admin", "a@x.com"),
                ("Admin", "b@y.com"),
                ("Admin", "1+admin@users.noreply.github.com"),
            ]
        )
        assert (
            resolve("Admin", "1+admin@users.noreply.github.com") == "admin@users.noreply.github.com"
        )

    def test_different_names_are_not_bridged(self) -> None:
        # Real email under one name, noreply under another -> stays split (the
        # name<->login bridge is out of scope for the simple version).
        resolve = build_identity_resolver(
            [
                ("Jane Doe", "jane@company.com"),
                ("jdoe", "12345+jdoe@users.noreply.github.com"),
            ]
        )
        assert (
            resolve("jdoe", "12345+jdoe@users.noreply.github.com")
            == "jdoe@users.noreply.github.com"
        )


# ---------------------------------------------------------------------------
# Union-find merge (E3-E5) and its guardrails
# ---------------------------------------------------------------------------

_NR = "@users.noreply.github.com"


def _groups(pairs, evidence=()):
    """The resolver's partition of the given emails, as a set of frozensets."""
    resolve = build_identity_resolver(pairs, evidence)
    out: dict[str, set[str]] = {}
    for name, email in pairs:
        out.setdefault(resolve(name, email), set()).add(email.lower())
    return {frozenset(g) for g in out.values()}, resolve


MERGE_CASES = [
    pytest.param(
        # A handle used as the name on several real emails, and a full name on
        # the login's noreply address: one person (E4 + E2).
        [
            ("Maya Rossi", f"mrossi{_NR}"),
            ("mrossi", f"12381+mrossi{_NR}"),
            ("mrossi", "maya.rossi@gmail.com"),
            ("mrossi", "maya@acme.io"),
        ],
        [{f"mrossi{_NR}", f"12381+mrossi{_NR}", "maya.rossi@gmail.com", "maya@acme.io"}],
        "Maya Rossi",
        id="login-named-real-emails",
    ),
    pytest.param(
        [
            ("Omar Haddad", f"5358+ohdev{_NR}"),
            ("ohdev", f"5358+ohdev{_NR}"),
            ("ohdev", "omar.h@gmail.com"),
        ],
        [{f"5358+ohdev{_NR}", "omar.h@gmail.com"}],
        "Omar Haddad",
        id="noreply-full-name-plus-handle-email",
    ),
    pytest.param(
        # Machine-local addresses fold into the one real email of that name (E5).
        [
            ("Lena Park", "lena@acme.io"),
            ("Lena Park", "lenapark@Lenas-MacBook-Pro.local"),
            ("Lena Park", "lenapark@mac.local.meter"),
            ("Lena Park", "lena@(none)"),
        ],
        [
            {
                "lena@acme.io",
                "lenapark@lenas-macbook-pro.local",
                "lenapark@mac.local.meter",
                "lena@(none)",
            }
        ],
        "Lena Park",
        id="machine-local-emails",
    ),
    pytest.param(
        # Same full name on noreply + one real email (E3), a local email (E5).
        [
            ("Tomas Berg", f"144+tberg{_NR}"),
            ("Tomas Berg", "tomas@acme.io"),
            ("Tomas Berg", "tomas@Tomass-MacBook-Pro-2.local"),
        ],
        [{f"144+tberg{_NR}", "tomas@acme.io", "tomas@tomass-macbook-pro-2.local"}],
        "Tomas Berg",
        id="full-name-noreply-and-local",
    ),
    pytest.param(
        # Two different people called Alex keep their own identities, and so
        # do two real emails under one full name: a name alone never merges.
        [
            ("Alex", "alex@one.com"),
            ("Alex", "alex@two.org"),
            ("Alex Kim", "akim@one.com"),
            ("Alex Kim", "alex.kim@two.org"),
        ],
        [{"alex@one.com"}, {"alex@two.org"}, {"akim@one.com"}, {"alex.kim@two.org"}],
        None,
        id="two-alexes-stay-apart",
    ),
    pytest.param(
        # A one-word name is too common to bridge a noreply login (E3/E5 need
        # 2+ words); the login is not that email's name either (no E4).
        [
            ("Kirill", f"80+kbast{_NR}"),
            ("Kirill", "kirill@other.pw"),
            ("Kirill", "kirill@laptop.local"),
        ],
        [{f"80+kbast{_NR}"}, {"kirill@other.pw"}, {"kirill@laptop.local"}],
        None,
        id="one-word-name-does-not-merge",
    ),
    pytest.param(
        # Generic and short logins never bridge by name.
        [
            ("admin", f"9+admin{_NR}"),
            ("admin", "ops@acme.io"),
            ("ubuntu", f"ubuntu{_NR}"),
            ("ubuntu", "ci@acme.io"),
            ("jo", f"3+jo{_NR}"),
            ("jo", "jo@acme.io"),
        ],
        [
            {f"9+admin{_NR}"},
            {"ops@acme.io"},
            {f"ubuntu{_NR}"},
            {"ci@acme.io"},
            {f"3+jo{_NR}"},
            {"jo@acme.io"},
        ],
        None,
        id="generic-login-collision",
    ),
    pytest.param(
        # A login that is the name of more than 3 real emails is a common word.
        [
            ("mike", f"7+mike{_NR}"),
            ("mike", "mike@a.com"),
            ("mike", "mike@b.com"),
            ("mike", "mike@c.com"),
            ("mike", "mike@d.com"),
        ],
        [{f"7+mike{_NR}"}, {"mike@a.com"}, {"mike@b.com"}, {"mike@c.com"}, {"mike@d.com"}],
        None,
        id="login-naming-too-many-emails",
    ),
    pytest.param(
        # Two different logins would land in one identity: roll the soft edges
        # back rather than guess which login is this person's.
        [
            ("Jane Doe", f"11+janed{_NR}"),
            ("Jane Doe", f"22+jdoe99{_NR}"),
            ("Jane Doe", "jane@corp.com"),
        ],
        [{f"11+janed{_NR}"}, {f"22+jdoe99{_NR}"}, {"jane@corp.com"}],
        None,
        id="two-login-conflict-rolls-back",
    ),
    pytest.param(
        # Same conflict reached through E4: two handles name one real email.
        [
            ("Pat Quinn", f"31+pquinn{_NR}"),
            ("Patrick", f"32+patq{_NR}"),
            ("pquinn", "pat@corp.com"),
            ("patq", "pat@corp.com"),
        ],
        [{f"31+pquinn{_NR}"}, {f"32+patq{_NR}"}, {"pat@corp.com"}],
        None,
        id="two-login-conflict-via-handles",
    ),
    pytest.param(
        # One shared alias committed under two people's names must not bridge
        # them: it matches a different real email per name, so it takes neither.
        # A shared machine-local address is no identity at all: each name's
        # commits from it join that person's own real email (E5).
        [
            ("Jane Doe", f"41+shared{_NR}"),
            ("John Smith", f"41+shared{_NR}"),
            ("Jane Doe", "jane@corp.com"),
            ("John Smith", "john@corp.com"),
            ("Jane Doe", "build@ci-box.local"),
            ("John Smith", "build@ci-box.local"),
        ],
        [
            {f"41+shared{_NR}"},
            {"jane@corp.com", "build@ci-box.local"},
            {"john@corp.com", "build@ci-box.local"},
        ],
        None,
        id="shared-alias-two-names-stays-apart",
    ),
    pytest.param(
        # A GitLab noreply address joins its owner's real email by full name,
        # and is never folded into another account that reused the login.
        [
            ("Jane Doe", "12-jdoe@users.noreply.gitlab.com"),
            ("Jane Doe", "jane@corp.com"),
            ("Jim Doe", "99-jdoe@users.noreply.gitlab.com"),
        ],
        [
            {"12-jdoe@users.noreply.gitlab.com", "jane@corp.com"},
            {"99-jdoe@users.noreply.gitlab.com"},
        ],
        None,
        id="gitlab-noreply-joins-by-name",
    ),
    pytest.param(
        # One login on two GitLab ids or hosts may be two accounts: a shared
        # real email must not bridge them.
        [
            ("john", "5-john@users.noreply.gitlab.com"),
            ("john", "9-john@users.noreply.corp.example"),
            ("john", "john@corp.com"),
        ],
        [
            {"5-john@users.noreply.gitlab.com"},
            {"9-john@users.noreply.corp.example"},
            {"john@corp.com"},
        ],
        None,
        id="gitlab-same-login-two-ids-stays-apart",
    ),
]


@pytest.mark.parametrize(("pairs", "expected", "display"), MERGE_CASES)
def test_identity_merge_table(pairs, expected, display) -> None:
    groups, resolve = _groups(pairs)
    assert groups == {frozenset(g) for g in expected}
    if display is not None:
        (key,) = {resolve(n, e) for n, e in pairs}
        assert resolve.display_name(key) == display


def test_a_shared_placeholder_email_is_no_identity() -> None:
    # An imported history's placeholder address (none@none) is shared by
    # everyone the import could not map: its authors stay apart by name, with
    # case folded (E6), and a one-word handle joins no real email by name alone.
    pairs = [
        ("andreymaz", "none@none"),
        ("AndreyMaz", "none@none"),
        ("theonlylawislove", "none@none"),
        ("Ben Foster", "none@none"),
        ("Ben Foster", "ben@corp.com"),
        ("AndreyMaz", "andrey@corp.com"),
        # Only one name uses this one (case aside): it stays that person's address.
        ("John Doe", "jdoe@intranet"),
        ("john doe", "jdoe@intranet"),
    ]
    resolve = build_identity_resolver(pairs)
    andrey = resolve("andreymaz", "none@none")
    assert andrey == resolve("AndreyMaz", "none@none")
    assert andrey.startswith("name:") and resolve.email(andrey) == ""
    assert resolve("theonlylawislove", "none@none") not in (andrey, "none@none")
    assert resolve("AndreyMaz", "andrey@corp.com") != andrey
    # A full name under a shared address still joins its one real email (E5).
    assert resolve("Ben Foster", "none@none") == resolve("Ben Foster", "ben@corp.com")
    assert resolve("john doe", "jdoe@intranet") == resolve("John Doe", "jdoe@intranet")
    assert resolve("John Doe", "jdoe@intranet") == "jdoe@intranet"
    assert len(resolve.people()) == 5


def test_names_that_differ_only_in_case_are_one_person_never_spellings() -> None:
    resolve = build_identity_resolver([("Carol", None), ("carol", None), ("Carole", None)])
    assert resolve("Carol", None) == resolve("carol", None) == "name:Carol"
    assert resolve("Carole", None) != resolve("Carol", None)


def test_bots_never_merge_and_are_not_people() -> None:
    pairs = [
        ("dependabot[bot]", f"49699333+dependabot[bot]{_NR}"),
        ("dependabot[bot]", f"dependabot[bot]{_NR}"),
        ("github-actions", "ci@acme.io"),
        ("Dana White", "dana@acme.io"),
    ]
    resolve = build_identity_resolver(pairs)
    bot = resolve("dependabot[bot]", f"49699333+dependabot[bot]{_NR}")
    assert resolve.is_bot(bot)
    assert resolve.is_bot(resolve("github-actions", "ci@acme.io"))
    assert resolve.people() == {"dana@acme.io"}


KIND_CASES = [
    ("copilot-swe-agent[bot]", "198982749+Copilot@users.noreply.github.com", "agent"),
    ("devin-ai-integration[bot]", "158243242+devin-ai-integration[bot]@users.noreply.github.com", "agent"),
    ("Cursor Agent", "cursoragent@cursor.com", "agent"),
    ("Claude", "noreply@anthropic.com", "agent"),
    ("Claude", "", "agent"),
    ("dependabot[bot]", f"49699333+dependabot[bot]{_NR}", "bot"),
    ("github-actions", "ci@acme.io", "bot"),
    ("renovate", "", "bot"),
    ("Deploy Bot", "deploy@acme.io", "bot"),
    ("deploy token", "project_42_bot_3f2a@noreply.gitlab.com", "bot"),
    ("Project Collection Build Service (contoso)", "build@contoso.com", "bot"),
    ("bitbucket-pipelines", "commits-noreply@bitbucket.org", "bot"),
    ("Dana White", "dana@acme.io", "human"),
    # Near misses stay people: no loose substring or first-name rules.
    ("Claudette Moreau", "claudette@acme.io", "human"),
    ("Netlify Johnson", "nj@acme.io", "human"),
    ("Aiden Coplin", "aiden@acme.io", "human"),
    ("renovate-fan", "fan@acme.io", "human"),
]


@pytest.mark.parametrize(("name", "email", "kind"), KIND_CASES)
def test_identity_kind_table(name, email, kind) -> None:
    assert identity_kind(name, email) == kind
    # is_bot keeps meaning "automation of any kind".
    assert is_bot(name, email) is (kind != "human")


def test_resolver_kinds_and_agent_label() -> None:
    pairs = [
        ("Cursor Agent", "cursoragent@cursor.com"),
        ("dependabot[bot]", f"49699333+dependabot[bot]{_NR}"),
        ("Dana White", "dana@acme.io"),
    ]
    resolve = build_identity_resolver(pairs)
    agent = resolve("Cursor Agent", "cursoragent@cursor.com")
    bot = resolve("dependabot[bot]", f"49699333+dependabot[bot]{_NR}")
    assert resolve.kind(agent) == "agent"
    assert resolve.agent_of(agent) == "cursor"
    assert resolve.kind(bot) == "bot"
    assert resolve.agent_of(bot) is None
    assert resolve.kind("dana@acme.io") == "human"
    assert resolve.agent_of("dana@acme.io") is None
    # An unknown key is a person, as before.
    assert resolve.kind("nobody@acme.io") == "human"
    assert resolve.people() == {"dana@acme.io"}
    assert resolve.is_bot(agent) and resolve.is_bot(bot)


def test_kind_vote_ties() -> None:
    # One email seen as a person once and as automation once: a tie stays human.
    shared = "ops@acme.io"
    resolve = build_identity_resolver([("Ops Team", shared), ("ops-bot", shared)])
    assert resolve.kind(shared) == "human"
    assert not resolve.is_bot(shared)
    # Automation wins a majority, and an agent/bot tie goes to the agent.
    resolve = build_identity_resolver(
        [("Claude", shared), ("ops-bot", shared), ("Claude", shared), ("ops-bot", shared)]
    )
    assert resolve.kind(shared) == "agent"
    assert resolve.agent_of(shared) == "claude"
    resolve = build_identity_resolver([("ops-bot", shared)] * 2 + [("Claude", shared)])
    assert resolve.kind(shared) == "bot"
    assert resolve.agent_of(shared) is None


def test_significance_skips_bots_but_keeps_agent_commits() -> None:
    msg = "refactor: migrate the cache to a write-through store"
    assert is_significant_commit(msg, "dependabot[bot]") is False
    assert is_significant_commit(msg, "Deploy Bot") is False
    assert is_significant_commit(msg, "Ada Lovelace") is True
    assert is_significant_commit(msg, "Cursor Agent", "cursoragent@cursor.com") is True


def test_active_contributors_count_people_only() -> None:
    ts = 1_700_000_000
    authors = [
        {"name": "Dana White", "email": "dana@acme.io", "last_commit_ts": ts},
        {"name": "Cursor Agent", "email": "cursoragent@cursor.com", "last_commit_ts": ts},
        {"name": "github-actions[bot]", "email": "", "last_commit_ts": ts},
        {"name": "Lee Park", "email": "lee@acme.io", "last_commit_ts": ts - 86400},
    ]
    assert count_active_contributors([{"top_authors_json": json.dumps(authors)}]) == 2


def test_co_author_trailer_alone_never_merges() -> None:
    # Only a trailer names the real email with the handle, so E4 has no author
    # row to stand on and the two stay apart. The trailer's name still counts
    # for the display name of the identity it points at.
    pairs = [("Ana Lima", "ana@a.io"), ("ana-l", f"7+ana-l{_NR}")]
    groups, resolve = _groups(pairs, evidence=[("ana-l", "ana@a.io"), ("Ana M. Lima", "ana@a.io")])
    assert groups == {frozenset({"ana@a.io"}), frozenset({f"7+ana-l{_NR}"})}
    assert resolve.display_name("ana@a.io") == "Ana Lima"


def test_display_name_prefers_a_full_name() -> None:
    resolve = build_identity_resolver([("mrossi", "m@acme.io")] * 5 + [("Maya Rossi", "m@acme.io")])
    assert resolve.display_name("m@acme.io") == "Maya Rossi"


# ---------------------------------------------------------------------------
# Whole-repo: one git log pass, trailers, and the truck factor
# ---------------------------------------------------------------------------


def _git_commit(repo: Path, author: str, message: str) -> None:
    (repo / "f.txt").write_text(f"{author}\n{message}\n")
    subprocess.run(["git", "add", "f.txt"], cwd=repo, check=True)
    env = {**os.environ, "GIT_COMMITTER_NAME": "Committer", "GIT_COMMITTER_EMAIL": "c@x.io"}
    subprocess.run(
        ["git", "commit", "-q", f"--author={author}", "-m", message],
        cwd=repo,
        check=True,
        env=env,
    )


def test_contributor_count_from_one_log_pass(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    authors = [
        f"Maya Rossi <12381+mrossi{_NR}>",
        "mrossi <maya.rossi@gmail.com>",
        "Lena Park <lena@acme.io>",
        "Lena Park <lenapark@Lenas-MacBook-Pro.local>",
        "Alex <alex@one.com>",
        "Alex <alex@two.org>",
        f"dependabot[bot] <49699333+dependabot[bot]{_NR}>",
        "Ana Lima <ana@a.io>",
    ]
    for n, author in enumerate(authors):
        _git_commit(tmp_path, author, f"change {n}")
    # The trailer pairs the handle with Ana's real email; it must not merge.
    _git_commit(tmp_path, f"ana-l <7+ana-l{_NR}>", "pair work\n\nCo-authored-by: ana-l <ana@a.io>")

    repo = git.Repo(tmp_path)
    shortlog = repo.git.shortlog("-sn", "HEAD").splitlines()
    # shortlog groups by name: it splits Maya and merges the two Alexes.
    assert len(shortlog) == 7
    # Maya, Lena, two Alexes, Ana, ana-l; the bot is not a person.
    assert count_people(repo, "HEAD") == 6
    assert capture_repo_totals(repo).total_contributor_count == 6


def test_truck_factor_counts_people_not_names() -> None:
    def meta(path: str, name: str, email: str) -> dict:
        return {
            "file_path": path,
            "primary_owner_name": name,
            "primary_owner_email": email,
            "bus_factor": 1,
        }

    rows = (
        [meta(f"a/{i}.py", "Maya Rossi", f"12381+mrossi{_NR}") for i in range(4)]
        + [meta(f"b/{i}.py", "Omar Haddad", "omar@acme.io") for i in range(3)]
        + [meta(f"c/{i}.py", "mrossi", "maya.rossi@gmail.com") for i in range(3)]
        + [meta(f"d/{i}.py", "Lena Park", "lena@acme.io") for i in range(2)]
        + [meta(f"e/{i}.py", "Ivan Petrov", "ivan@acme.io") for i in range(2)]
    )
    # Keyed by name it takes 3 owners (4 + 3 + 3) to pass half of 14 files;
    # as people Maya owns 7 and Omar 3, so 2 do.
    assert build_people(rows)["truck_factor"] == 2
    bots = [meta(f"z/{i}.py", "dependabot[bot]", f"1+dependabot[bot]{_NR}") for i in range(9)]
    people = build_people(rows + bots)
    # Automation owns nothing: the bot's 9 files neither count nor move the factor.
    assert people["owner_count"] == 4
    assert people["truck_factor"] == 2


# ---------------------------------------------------------------------------
# Per-file figures and per-commit tallies key on people, not display names
# ---------------------------------------------------------------------------

_SWATI = [
    "Swati Ahuja <swati@gmail.com>",
    "swati510 <swati@gmail.com>",
    f"Swati Ahuja <35968565+swati510{_NR}>",
]


def _append_commit(repo: Path, author: str, message: str) -> None:
    with (repo / "f.txt").open("a") as fh:
        fh.write(f"{message}\n")
    subprocess.run(["git", "add", "f.txt"], cwd=repo, check=True)
    env = {**os.environ, "GIT_COMMITTER_NAME": "Committer", "GIT_COMMITTER_EMAIL": "c@x.io"}
    subprocess.run(
        ["git", "commit", "-q", f"--author={author}", "-m", message],
        cwd=repo,
        check=True,
        env=env,
    )


def _one_person_three_ways(repo: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    authors = [*_SWATI * 3, "Raghav C <raghav@acme.io>"]
    for n, author in enumerate(authors):
        _append_commit(repo, author, f"change {n}")


@pytest.mark.parametrize("repo_wide", [True, False])
def test_file_owners_merge_one_person_across_names_and_emails(
    tmp_path: Path, repo_wide: bool
) -> None:
    from repowise.core.ingestion.git_indexer.file_history import index_file
    from repowise.core.ingestion.git_indexer.records import repo_people

    _one_person_three_ways(tmp_path)
    repo = git.Repo(tmp_path)
    meta = index_file(
        repo,
        "f.txt",
        repo_path=tmp_path,
        commit_limit=100,
        follow_renames=False,
        resolve=repo_people(repo) if repo_wide else None,
    )
    top = json.loads(meta["top_authors_json"])
    # Keyed by name: Swati Ahuja 6, swati510 3, Raghav 1, so three
    # contributors and a bus factor of 2. As people: Swati 9 of 10.
    assert [(a["name"], a["email"], a["commit_count"]) for a in top] == [
        ("Swati Ahuja", "swati@gmail.com", 9),
        ("Raghav C", "raghav@acme.io", 1),
    ]
    assert meta["contributor_count"] == 2
    assert meta["bus_factor"] == 1
    # Blame credits Swati's lines to the same person and finds her commits.
    assert meta["primary_owner_name"] == "Swati Ahuja"
    assert meta["primary_owner_email"] == "swati@gmail.com"
    assert meta["primary_owner_line_pct"] == pytest.approx(0.9)
    assert meta["primary_owner_commit_pct"] == pytest.approx(0.9)


def test_blame_owner_in_range_merges_names_on_one_email() -> None:
    from repowise.core.ingestion.git_indexer.function_blame import BlameIndex, owner_in_range

    a, b, c = "a" * 40, "b" * 40, "c" * 40
    idx = BlameIndex(
        lines={1: (a, 1), 2: (a, 1), 3: (b, 1), 4: (b, 1), 5: (c, 1), 6: (c, 1), 7: (c, 1)},
        authors={
            a: ("Swati Ahuja", "swati@gmail.com"),
            b: ("swati510", "swati@gmail.com"),
            c: ("Raghav C", "raghav@acme.io"),
        },
    )
    # By name Raghav's three lines lead 3-2-2; as one person Swati wrote four.
    assert owner_in_range(idx, 1, 7) == ("Swati Ahuja", "swati@gmail.com", pytest.approx(4 / 7))


def test_commit_experience_counts_one_person_across_emails() -> None:
    from repowise.core.ingestion.git_indexer.commit_rows import author_experience_by_sha

    commits = [
        {"sha": "s1", "author_name": "Swati Ahuja", "author_email": "swati@gmail.com", "ts": 1},
        {"sha": "s2", "author_name": "Swati Ahuja", "author_email": f"9+swati510{_NR}", "ts": 2},
        {"sha": "s3", "author_name": "swati510", "author_email": "swati@gmail.com", "ts": 3},
    ]
    assert author_experience_by_sha(commits) == {"s1": 0, "s2": 1, "s3": 2}


def test_action_authors_fold_one_person_and_find_the_owner_by_any_email() -> None:
    from datetime import UTC, datetime

    from repowise.core.analysis.actions.build import build_authors

    old, new = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 6, 1, tzinfo=UTC)
    rows = [
        {"author_name": "Swati Ahuja", "author_email": "swati@gmail.com", "committed_at": old},
        {"author_name": "Swati Ahuja", "author_email": f"9+swati510{_NR}", "committed_at": new},
        {"author_name": "Raghav C", "author_email": "raghav@acme.io", "committed_at": new},
    ]
    out = build_authors(rows, since=datetime(2026, 5, 1, tzinfo=UTC))
    assert out["active_authors_90d"] == 2
    # The owner's stored real email finds her recent noreply commit.
    assert out["author_last_commit"]["swati@gmail.com"] == new


def test_action_authors_find_a_name_only_owner() -> None:
    from datetime import UTC, datetime

    from repowise.core.analysis.actions.build import build_authors

    when = datetime(2026, 6, 1, tzinfo=UTC)
    out = build_authors(
        [{"author_name": "Jane Doe", "author_email": "", "committed_at": when}], since=None
    )
    assert out["author_last_commit"][author_identity_key("Jane Doe", "")] == when


def test_a_screen_joins_the_same_full_name_and_nothing_else() -> None:
    people = [
        ("Ann Lee", "ann@mail.example"),
        ("Sam", "sam@mail.example"),
        ("ann  LEE", "lee@work.example"),
        ("Sam", "sam@work.example"),
        ("dependabot[bot] app", "dependabot[bot]@users.noreply.github.com"),
        ("dependabot[bot] app", "other+dependabot[bot]@users.noreply.github.com"),
        (None, "x@mail.example"),
    ]
    assert same_person_on_screen(people) == [[0, 2], [1], [3], [4], [5], [6]]
    # The resolver behind every stored number still keeps them apart.
    resolve = build_identity_resolver(people)
    assert resolve(*people[0]) != resolve(*people[2])
