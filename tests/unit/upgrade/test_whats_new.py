"""Tests for the CLI release-news presenter."""

from __future__ import annotations

from rich.console import Console

import repowise.cli.whats_new as wn
from repowise.cli.update_check import UpdateCheck
from repowise.core.upgrade.changelog import parse_changelog

SAMPLE = """## [0.21.0] - 2026-06-19
### Added
- New thing.

## [0.20.0] - 2026-06-16
### Fixed
- Old fix.
"""


def _redirect_global_dir(monkeypatch, tmp_path):
    monkeypatch.setattr(wn, "user_global_dir", lambda: tmp_path)


def test_find_changelog_honours_env_override(monkeypatch, tmp_path):
    cl = tmp_path / "MY_CHANGELOG.md"
    cl.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setenv("REPOWISE_CHANGELOG", str(cl))
    assert wn.find_changelog_path() == cl


def test_find_changelog_ignores_cwd(monkeypatch, tmp_path):
    """A foreign docs/CHANGELOG.md in the cwd must not shadow repowise's own."""
    monkeypatch.delenv("REPOWISE_CHANGELOG", raising=False)
    foreign = tmp_path / "docs" / "CHANGELOG.md"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("## [99.0.0] - x\n### Added\n- not repowise\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    found = wn.find_changelog_path()
    # Either the real source changelog or the bundled copy, never the cwd one.
    assert found != foreign
    assert found is not None


def test_find_changelog_reads_the_checkout_else_the_bundled_copy(monkeypatch, tmp_path):
    monkeypatch.delenv("REPOWISE_CHANGELOG", raising=False)
    source = tmp_path / "docs" / "CHANGELOG.md"
    source.parent.mkdir(parents=True)
    source.write_text("## [1.0.0] - x\n", encoding="utf-8")
    monkeypatch.setattr(wn, "checkout_root", lambda: tmp_path)
    assert wn.find_changelog_path() == source
    monkeypatch.setattr(wn, "checkout_root", lambda: None)
    assert wn.find_changelog_path() == wn._BUNDLED_CHANGELOG


def test_load_changelog_entries_from_override(monkeypatch, tmp_path):
    cl = tmp_path / "CHANGELOG.md"
    cl.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setenv("REPOWISE_CHANGELOG", str(cl))
    entries = wn.load_changelog_entries()
    assert [e.version for e in entries] == ["0.21.0", "0.20.0"]


def test_last_seen_roundtrip(monkeypatch, tmp_path):
    _redirect_global_dir(monkeypatch, tmp_path)
    assert wn.read_last_seen_version() is None
    wn.write_last_seen_version("0.21.0")
    assert wn.read_last_seen_version() == "0.21.0"
    # An older install never lowers the marker; a newer one raises it.
    wn.write_last_seen_version("0.20.0")
    assert wn.read_last_seen_version() == "0.21.0"
    wn.write_last_seen_version("0.22.0")
    assert wn.read_last_seen_version() == "0.22.0"


def test_last_seen_equal_or_suffixed_version_keeps_the_number(monkeypatch, tmp_path):
    _redirect_global_dir(monkeypatch, tmp_path)
    wn.write_last_seen_version("0.22.0")
    wn.write_last_seen_version("0.22.0")
    assert wn.read_last_seen_version() == "0.22.0"
    # A pre-release or dev build of the same number compares equal, never lower.
    wn.write_last_seen_version("0.22.0rc1")
    assert wn.read_last_seen_version() == "0.22.0rc1"
    wn.write_last_seen_version("0.21.9.dev1")
    assert wn.read_last_seen_version() == "0.22.0rc1"


def test_last_seen_unparsable_marker_is_replaced(monkeypatch, tmp_path):
    _redirect_global_dir(monkeypatch, tmp_path)
    wn.write_last_seen_version("not-a-version")
    wn.write_last_seen_version("0.20.0")
    assert wn.read_last_seen_version() == "0.20.0"


def test_render_whats_new_returns_false_when_nothing_new():
    import io

    entries = parse_changelog(SAMPLE)
    console = Console(file=io.StringIO(), width=100)
    assert wn.render_whats_new(console, entries, since_version="0.21.0") is False


def test_render_whats_new_renders_new_entries():
    entries = parse_changelog(SAMPLE)
    import io

    buf = io.StringIO()
    console = Console(file=buf, width=100)
    rendered = wn.render_whats_new(entries=entries, console=console, since_version="0.20.0")
    assert rendered is True
    assert "0.21.0" in buf.getvalue()
    assert "New thing" in buf.getvalue()


def test_render_whats_new_empty_entries_shows_fallback_link():
    import io

    buf = io.StringIO()
    console = Console(file=buf, width=100)
    assert wn.render_whats_new(console, [], since_version=None) is False
    assert wn.RELEASES_URL in buf.getvalue()


def _upgrade_panel(text: str, since: str, up_to: str, monkeypatch) -> str:
    """What an interactive ``update`` prints for a store written by *since*."""
    import io

    from repowise import cli
    from repowise.cli import update_check
    from repowise.cli.commands.update_cmd import command

    buf = io.StringIO()
    monkeypatch.setattr(cli, "__version__", up_to)
    monkeypatch.setattr(command, "console", Console(file=buf, width=160))
    monkeypatch.setattr(wn, "load_changelog_entries", lambda: parse_changelog(text))
    monkeypatch.setattr(update_check, "get_cli_update_check_cached", lambda: _check(None))
    command._surface_release_news(written_by=since)
    return buf.getvalue()


def _release(version: str) -> str:
    highlights = "".join(f"- **Title {version} {n}** · A long blurb. → /x\n" for n in range(5))
    bullets = "".join(f"- **Fix {n}** (#{n}). A whole paragraph.\n" for n in range(20))
    return f"## [{version}] - 2026-12-01\n\n### Highlights\n\n{highlights}\n### Added\n\n{bullets}\n"


def test_update_after_an_upgrade_shows_one_line_per_highlight(monkeypatch):
    out = _upgrade_panel(_release("0.66.0"), "0.65.0", "0.66.0", monkeypatch)
    assert len(out.splitlines()) <= 15
    assert all(f"Title 0.66.0 {n}" in out for n in range(5))
    assert "A long blurb" not in out
    assert "A whole paragraph" not in out
    assert "repowise whats-new" in out
    assert wn.UPGRADING_URL in out


def test_update_over_many_releases_names_the_ones_left_out(monkeypatch):
    text = "".join(_release(f"0.{minor}.0") for minor in range(66, 58, -1))
    out = _upgrade_panel(text, "0.59.0", "0.66.0", monkeypatch)
    assert "v0.62.0" in out
    assert "v0.61.0" not in out
    assert "...and 2 earlier release(s)" in out


def test_update_to_a_patch_release_points_at_the_notes(monkeypatch):
    text = "## [0.66.1] - 2026-12-01\n\n### Fixed\n\n- One fix.\n"
    out = _upgrade_panel(text, "0.66.0", "0.66.1", monkeypatch)
    assert "v0.66.1" in out
    assert "One fix" not in out
    assert "repowise whats-new" in out


def test_the_upgrading_link_names_a_section_that_exists():
    from pathlib import Path

    page = Path(__file__).resolve().parents[3] / "docs/reference/UPGRADING.md"
    anchor = wn.UPGRADING_URL.rsplit("#", 1)[1]
    headings = [ln.lstrip("# ") for ln in page.read_text(encoding="utf-8").splitlines() if ln[:1] == "#"]
    assert anchor in {h.lower().replace(" ", "-") for h in headings}


def _check(update_available, latest="9.9.9", command="pipx upgrade repowise"):
    return UpdateCheck(
        current_version="0.21.0",
        latest_version=latest,
        resolved_executable=None,
        running_executable="repowise",
        python="python",
        update_available=update_available,
        suggested_command=command,
        install_hint="pipx",
    )


def test_advisory_prints_when_update_available(monkeypatch):
    import io

    monkeypatch.setattr("sys.platform", "linux")
    buf = io.StringIO()
    console = Console(file=buf, width=100)
    assert wn.render_update_advisory(console, _check(True)) is True
    assert "9.9.9" in buf.getvalue()
    assert "pipx upgrade repowise" in buf.getvalue()


def test_advisory_warns_windows_users_to_stop_locking_processes_first(monkeypatch):
    import io

    monkeypatch.setattr("sys.platform", "win32")
    buf = io.StringIO()
    console = Console(file=buf, width=200)

    assert (
        wn.render_update_advisory(
            console,
            _check(True, command="uv tool upgrade repowise"),
        )
        is True
    )

    out = buf.getvalue()
    rendered = " ".join(out.split())
    assert "stop any running Repowise server or MCP process before upgrading" in rendered
    assert "Repowise: Stop Server" in rendered
    assert "only stops a server started by the VS Code extension" in rendered
    assert "stop the server in its terminal" in rendered
    assert rendered.index("before upgrading") < rendered.index("uv tool upgrade repowise")


def test_advisory_preserves_non_windows_output(monkeypatch):
    import io

    monkeypatch.setattr("sys.platform", "linux")
    buf = io.StringIO()
    console = Console(file=buf, width=200)

    assert wn.render_update_advisory(console, _check(True)) is True

    assert (
        buf.getvalue().strip()
        == "repowise 9.9.9 is available (you have 0.21.0). Upgrade: pipx upgrade repowise"
    )


def test_advisory_silent_when_up_to_date():
    import io

    buf = io.StringIO()
    console = Console(file=buf, width=100)
    assert wn.render_update_advisory(console, _check(False)) is False
    assert buf.getvalue() == ""


def test_advisory_silent_when_latest_unknown():
    import io

    buf = io.StringIO()
    console = Console(file=buf, width=100)
    assert wn.render_update_advisory(console, _check(None, latest=None)) is False


def test_render_whats_new_leads_with_highlights_and_numbers(monkeypatch):
    import io

    text = (
        "## [0.57.0] - 2026-10-20\n\nSummary.\n\n### Highlights\n\n"
        "- **Charts in chat** · Any chart. → /repos/:id/chat\n\n"
        "### Added\n\n- A feature.\n"
    )
    stats = {
        "0.57.0": {
            "since": "0.56.0",
            "days": 3,
            "prs": 205,
            "contributors": 24,
            "first_time_contributors": 11,
            "files_changed": 1226,
            "lines_added": 103206,
            "lines_removed": 11127,
        }
    }
    monkeypatch.setattr(wn, "load_release_stats", lambda: stats)
    buf = io.StringIO()
    console = Console(file=buf, width=200)
    assert wn.render_whats_new(console, parse_changelog(text), since_version="0.56.0")
    out = buf.getvalue()
    assert out.index("Charts in chat") < out.index("205 pull requests") < out.index("A feature")
    assert "24 contributors (11 first-time)" in out
    assert "+103,206 / -11,127 lines" in out


def test_numbers_line_tolerates_missing_figures():
    assert wn.numbers_line(None) is None
    assert wn.numbers_line({"prs": 1}) is None
