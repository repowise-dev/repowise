"""Tests for the shared release-info layer in core (version compare, PyPI cache,
bundled changelog)."""

from __future__ import annotations

import json

import pytest

import repowise.core.upgrade.release as rel
from repowise.core.upgrade.release import (
    BUNDLED_CHANGELOG_PATH,
    ReleaseCheck,
    check_latest_version_cached,
    is_newer_version,
    load_bundled_changelog,
    parse_release,
)

# --- version compare ------------------------------------------------------


def test_is_newer_version():
    assert is_newer_version("0.22.0", "0.21.0")
    assert is_newer_version("0.21.2", "0.21")  # padded compare
    assert not is_newer_version("0.21.0", "0.21.0")
    assert not is_newer_version("0.20.0", "0.21.0")


def test_is_newer_version_unparsable_is_false():
    assert not is_newer_version("garbage", "0.21.0")
    assert not is_newer_version("0.21.0", "")


def test_parse_release_ignores_suffix():
    assert parse_release("0.15.2-rc1") == (0, 15, 2)
    assert parse_release("1.2") == (1, 2)
    assert parse_release("nope") is None


# --- bundled changelog ----------------------------------------------------


def test_bundled_changelog_exists_and_parses():
    assert BUNDLED_CHANGELOG_PATH.is_file()
    entries = load_bundled_changelog()
    assert len(entries) > 0
    assert all(e.version for e in entries)


# --- cached PyPI check ----------------------------------------------------


def _redirect_cache(monkeypatch, tmp_path):
    monkeypatch.setattr(rel, "_CACHE_PATH", tmp_path / "update-check.json")


def test_check_latest_version_cached_miss_then_hit(monkeypatch, tmp_path):
    _redirect_cache(monkeypatch, tmp_path)
    calls = {"n": 0}

    def _fetch(timeout=2.0):
        calls["n"] += 1
        return "9.9.9", None

    monkeypatch.setattr(rel, "fetch_latest_version", _fetch)

    first = check_latest_version_cached("0.21.0")
    second = check_latest_version_cached("0.21.0")

    assert calls["n"] == 1  # second served from cache
    assert isinstance(first, ReleaseCheck)
    assert first.latest_version == "9.9.9"
    assert first.update_available is True
    assert second.update_available is True


def test_check_latest_version_cached_recomputes_against_current(monkeypatch, tmp_path):
    _redirect_cache(monkeypatch, tmp_path)
    (tmp_path / "update-check.json").write_text(
        json.dumps({"checked_at": rel.time.time(), "latest_version": "0.21.0", "error": None}),
        encoding="utf-8",
    )
    # Cache hit; latest == current -> no update available.
    result = check_latest_version_cached("0.21.0")
    assert result.update_available is False


def test_check_latest_version_unknown_when_fetch_fails(monkeypatch, tmp_path):
    _redirect_cache(monkeypatch, tmp_path)
    monkeypatch.setattr(rel, "fetch_latest_version", lambda timeout=2.0: (None, "offline"))
    result = check_latest_version_cached("0.21.0")
    assert result.latest_version is None
    assert result.update_available is None
    assert result.error == "offline"


def test_expired_cache_refetches(monkeypatch, tmp_path):
    _redirect_cache(monkeypatch, tmp_path)
    (tmp_path / "update-check.json").write_text(
        json.dumps({"checked_at": 0, "latest_version": "1.0.0", "error": None}),
        encoding="utf-8",
    )
    monkeypatch.setattr(rel, "fetch_latest_version", lambda timeout=2.0: ("9.9.9", None))
    result = check_latest_version_cached("0.21.0", ttl_hours=24)
    assert result.latest_version == "9.9.9"


def test_check_latest_version_cached_does_not_poison_on_failure(monkeypatch, tmp_path):
    """A failed fetch is kept for the short empty TTL, then retried."""
    _redirect_cache(monkeypatch, tmp_path)
    calls = {"n": 0}

    def _fetch(timeout=2.0):
        calls["n"] += 1
        if calls["n"] == 1:
            return None, "offline"
        return "9.9.9", None

    monkeypatch.setattr(rel, "fetch_latest_version", _fetch)

    first = check_latest_version_cached("0.21.0", ttl_hours=1)
    assert first.latest_version is None
    assert first.update_available is None
    assert first.error == "offline"

    # Second call inside the short TTL serves the cached failure, no refetch.
    second = check_latest_version_cached("0.21.0", ttl_hours=1)
    assert calls["n"] == 1
    assert second.latest_version is None
    assert second.error == "offline"

    # Once the short TTL passes, the next call refetches.
    cache = json.loads((tmp_path / "update-check.json").read_text(encoding="utf-8"))
    cache["checked_at"] = rel.time.time() - 16 * 60
    (tmp_path / "update-check.json").write_text(json.dumps(cache), encoding="utf-8")

    third = check_latest_version_cached("0.21.0", ttl_hours=1)
    assert calls["n"] == 2
    assert third.latest_version == "9.9.9"
    assert third.update_available is True


def test_check_latest_version_cached_serves_failure_inside_short_ttl(monkeypatch, tmp_path):
    """A failure row younger than 15 minutes is served without refetching."""
    _redirect_cache(monkeypatch, tmp_path)
    (tmp_path / "update-check.json").write_text(
        json.dumps(
            {
                "checked_at": rel.time.time() - 5 * 60,
                "latest_version": None,
                "error": "timed out",
            }
        ),
        encoding="utf-8",
    )
    calls = {"n": 0}

    def _fetch(timeout=2.0):
        calls["n"] += 1
        return "9.9.9", None

    monkeypatch.setattr(rel, "fetch_latest_version", _fetch)

    result = check_latest_version_cached("0.21.0", ttl_hours=24)
    assert calls["n"] == 0
    assert result.latest_version is None
    assert result.update_available is None
    assert result.error == "timed out"


def test_check_latest_version_cached_refetches_failure_after_short_ttl(monkeypatch, tmp_path):
    """A failure row older than 15 minutes is refetched, even within the full TTL."""
    _redirect_cache(monkeypatch, tmp_path)
    (tmp_path / "update-check.json").write_text(
        json.dumps(
            {
                "checked_at": rel.time.time() - 16 * 60,
                "latest_version": None,
                "error": "timed out",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(rel, "fetch_latest_version", lambda timeout=2.0: ("9.9.9", None))

    result = check_latest_version_cached("0.21.0", ttl_hours=24)
    assert result.latest_version == "9.9.9"
    assert result.update_available is True


def test_check_latest_version_cached_success_keeps_full_ttl(monkeypatch, tmp_path):
    """A success row is still served for the full TTL, past the short TTL."""
    _redirect_cache(monkeypatch, tmp_path)
    (tmp_path / "update-check.json").write_text(
        json.dumps(
            {
                "checked_at": rel.time.time() - 2 * 3600,
                "latest_version": "9.9.9",
                "error": None,
            }
        ),
        encoding="utf-8",
    )
    calls = {"n": 0}

    def _fetch(timeout=2.0):
        calls["n"] += 1
        return "9.9.9", None

    monkeypatch.setattr(rel, "fetch_latest_version", _fetch)

    result = check_latest_version_cached("0.21.0", ttl_hours=24)
    assert calls["n"] == 0
    assert result.latest_version == "9.9.9"
    assert result.update_available is True


def test_check_latest_version_cached_off_switch_writes_nothing(monkeypatch, tmp_path):
    """With the network off, a miss returns the error and writes no cache row."""
    _redirect_cache(monkeypatch, tmp_path)
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")
    monkeypatch.setattr(
        rel, "fetch_latest_version", lambda timeout=2.0: (None, "network checks are off")
    )

    result = check_latest_version_cached("0.21.0")
    assert result.latest_version is None
    assert result.error == "network checks are off"
    assert not (tmp_path / "update-check.json").exists()


# --- offline / opt-out switches -------------------------------------------


@pytest.mark.parametrize("var", ["REPOWISE_OFFLINE", "DO_NOT_TRACK"])
def test_network_off_switches_skip_release_fetches(monkeypatch, var):
    import httpx

    def _boom(*args, **kwargs):
        raise AssertionError("network call made with an off switch set")

    monkeypatch.setattr(httpx, "get", _boom)
    monkeypatch.setenv(var, "1")
    latest, error = rel.fetch_latest_version()
    assert latest is None and error
    assert rel.fetch_release_highlights("1.0.0") is None


def test_an_off_switch_leaves_no_empty_highlights_cache(monkeypatch, tmp_path):
    """Offline must not cache "no highlights", or they stay hidden once back online."""
    cache = tmp_path / "highlights.json"
    monkeypatch.setattr(rel, "_HIGHLIGHTS_CACHE_PATH", cache)
    monkeypatch.setenv("REPOWISE_OFFLINE", "1")

    assert rel.latest_highlights_cached("1.0.0") == []
    assert not cache.exists()


def test_do_not_track_zero_keeps_the_network_on(monkeypatch):
    from repowise.core.platform.telemetry import network_disabled

    for var in ("REPOWISE_OFFLINE", "REPOWISE_TELEMETRY_DISABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("DO_NOT_TRACK", "0")

    assert network_disabled() is False


def test_telemetry_opt_out_keeps_the_release_check(monkeypatch):
    """Turning telemetry off must not hide upgrade notices; only the network switches do."""
    import httpx

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"info": {"version": "9.9.9"}}

    for var in ("REPOWISE_OFFLINE", "DO_NOT_TRACK"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REPOWISE_TELEMETRY_DISABLED", "1")
    monkeypatch.setattr(httpx, "get", lambda url, timeout: _Resp())

    assert rel.fetch_latest_version() == ("9.9.9", None)


# --- upgrade command ------------------------------------------------------


@pytest.mark.parametrize(
    ("executable", "expected"),
    [
        ("/home/u/.local/share/uv/tools/repowise/bin/python", "uv tool upgrade repowise"),
        (
            r"C:\Users\u\AppData\Roaming\uv\tools\repowise\Scripts\python.exe",
            "uv tool upgrade repowise",
        ),
        ("/home/u/.local/share/pipx/venvs/repowise/bin/python", "pipx upgrade repowise"),
        (r"C:\Users\u\pipx\venvs\repowise\Scripts\python.exe", "pipx upgrade repowise"),
        ("/opt/venv/bin/python", "/opt/venv/bin/python -m pip install -U repowise"),
    ],
)
def test_running_upgrade_command_follows_the_interpreter(monkeypatch, executable, expected):
    monkeypatch.setattr(rel.sys, "executable", executable)
    monkeypatch.setattr(rel, "editable_checkout", lambda: None)

    assert rel.running_upgrade_command() == expected


def test_editable_checkout_is_a_repowise_checkout_with_git(monkeypatch, tmp_path):
    monkeypatch.setattr(rel, "checkout_root", lambda: tmp_path)
    assert rel.editable_checkout() is None  # an unpacked archive
    (tmp_path / ".git").mkdir()
    assert rel.editable_checkout() == tmp_path
    monkeypatch.setattr(rel, "checkout_root", lambda: None)
    assert rel.editable_checkout() is None


def test_running_upgrade_command_in_a_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(rel.sys, "executable", "/opt/venv/bin/python")
    monkeypatch.setattr(rel, "editable_checkout", lambda: tmp_path)

    assert rel.running_upgrade_command() == (
        f"cd {tmp_path} && git pull && /opt/venv/bin/python -m pip install -e ."
    )
