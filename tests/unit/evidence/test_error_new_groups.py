"""Which error groups are new since a workload's earlier runs (``error_groups.new_groups``)."""

from __future__ import annotations

from datetime import UTC, datetime

from repowise.core.evidence import error_groups
from repowise.core.evidence.error_groups import (
    fingerprint_key,
    fingerprint_version,
    group_key,
    new_groups,
)

FN = "app/api.py::get_user"


def _g(key: str, **kw) -> dict:
    base = {
        "group_key": key,
        "handled": False,
        "level": "error",
        "count": 5,
        "users": None,
        "raised_in": FN,
        "first_seen": "2026-12-07T10:00:00+00:00",
        "seen_scope": "window",
    }
    base.update(kw)
    return base


def _keys(found) -> list[str]:
    return [g["group_key"] for g in found]


def test_a_key_no_earlier_run_held_is_new_and_a_recurring_one_is_not():
    found = new_groups([_g("sentry:a"), _g("sentry:b")], {"sentry:a"})
    assert _keys(found) == ["sentry:b"]


def test_a_first_run_is_the_baseline_and_an_empty_earlier_run_is_not():
    assert new_groups([_g("sentry:a")], None) == []
    assert _keys(new_groups([_g("sentry:a")], set())) == ["sentry:a"]


def test_the_precision_rule_keeps_only_unhandled_placed_groups_past_a_floor():
    groups = [
        _g("few", count=4, users=1),
        _g("users", count=1, users=2),
        _g("handled", handled=True),
        _g("handled_unknown", handled=None),
        _g("unplaced", raised_in=None),
        _g("warning", level="warning"),
        _g("level_unknown", level=None),
        _g("fatal", level="fatal"),
    ]
    assert _keys(new_groups(groups, set())) == ["users", "fatal"]


def test_the_rule_is_parameters():
    groups = [_g("handled", handled=True), _g("few", count=1), _g("unplaced", raised_in=None)]
    found = new_groups(
        groups, set(), unhandled_only=False, min_count=1, placed_only=False, levels=None
    )
    assert _keys(found) == ["handled", "few", "unplaced"]


def test_a_fingerprint_version_bump_is_a_baseline_for_fp_groups_only(monkeypatch):
    old = fingerprint_key("a" * 64)
    assert old == f"fp:{'a' * 64}" and fingerprint_version(old) == 1
    monkeypatch.setattr(error_groups, "ERROR_FINGERPRINT_VERSION", 2)
    bumped = group_key(None, "b" * 64, True, None)
    assert bumped == f"fp2:{'b' * 64}" and fingerprint_version(bumped) == 2
    assert fingerprint_version("sentry:sentry.io/acme/api:1") is None
    assert fingerprint_version("event:9f1c") is None
    # A provider id shaped like a versioned key is not one: no whole fingerprint.
    assert fingerprint_version("fp2:payments") is None
    assert fingerprint_version(f"fp²:{'a' * 64}") is None  # not an ASCII digit
    assert fingerprint_version(f"fp:{'A' * 64}") is None  # fingerprints are lowercase

    earlier = {old, "sentry:a"}
    found = new_groups([_g(bumped), _g("sentry:b")], earlier)
    # Every fp group re-keys at a bump: none of them is new, a provider's still is.
    assert _keys(found) == ["sentry:b"]
    # Once an earlier run holds a key of the new version, its fp groups compare again.
    assert _keys(new_groups([_g(bumped)], {fingerprint_key("c" * 64)})) == [bumped]
    # Earlier runs at both versions: the new version's keys compare as usual.
    assert _keys(new_groups([_g(bumped)], {old, fingerprint_key("c" * 64)})) == [bumped]
    # Earlier runs with no fp group at all: nothing to re-key, so a fp group is new.
    assert _keys(new_groups([_g(bumped)], {"sentry:a"})) == [bumped]


def test_a_group_the_provider_saw_before_the_oldest_stored_run_is_not_new():
    since = datetime(2026, 12, 7, tzinfo=UTC)
    groups = [
        _g("old", first_seen="2026-11-01T00:00:00+00:00", seen_scope="lifetime"),
        _g("fresh", first_seen="2026-12-07T09:00:00+00:00", seen_scope="lifetime"),
        # Window-scoped first_seen says nothing about the group's life.
        _g("windowed", first_seen="2026-11-01T00:00:00+00:00", seen_scope="window"),
        _g("unknown", first_seen=None, seen_scope="lifetime"),
    ]
    found = new_groups(groups, set(), remembered_since=since)
    assert _keys(found) == ["fresh", "windowed", "unknown"]


def test_after_a_run_cut_groups_only_a_group_first_seen_since_is_new():
    cut = datetime(2026, 12, 7, tzinfo=UTC)
    groups = [
        _g("before", first_seen="2026-12-06T00:00:00+00:00", seen_scope="lifetime"),
        _g("after", first_seen="2026-12-07T01:00:00+00:00", seen_scope="lifetime"),
        _g("at", first_seen="2026-12-07T00:00:00+00:00", seen_scope="lifetime"),
        # No lifetime first_seen: the cut run may have held it.
        _g("windowed", first_seen="2026-12-07T01:00:00+00:00", seen_scope="window"),
    ]
    assert _keys(new_groups(groups, set(), cut_since=cut)) == ["after", "at"]
