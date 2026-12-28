"""Tests for the helpers behind ``repowise status``."""

from __future__ import annotations

from pathlib import Path

from repowise.cli.commands import status_cmd


def test_health_line_for_a_repo_with_no_scored_file(monkeypatch) -> None:
    """Every file is in a language health has no dialect for: say so, never crash."""
    from repowise.cli.commands import status_cmd

    monkeypatch.setattr(
        status_cmd,
        "_query_health",
        lambda _path: {"average_health": None, "unanalysed_file_count": 2992},
    )
    line = status_cmd._query_health_line(Path("."))
    assert line is not None and "not analysed" in line and "2992" in line


def _health(**over) -> dict:
    return {
        "average_health": 10.0,
        "file_count": 4,
        "unanalysed_file_count": 0,
        "analysed_share": 1.0,
        "worst_performer_path": "a.swift",
        "worst_performer_score": 10.0,
        **over,
    }


def test_health_line_withholds_the_band_on_a_mostly_unanalysed_repo(monkeypatch) -> None:
    monkeypatch.setattr(
        status_cmd,
        "_query_health",
        lambda _path: _health(unanalysed_file_count=431, analysed_share=4 / 435),
    )
    line = status_cmd._query_health_line(Path("."))
    assert line is not None
    assert "Excellent" not in line
    assert "analysed 4 of 435 code files" in line


def test_health_line_is_unchanged_when_fully_analysed(monkeypatch) -> None:
    monkeypatch.setattr(status_cmd, "_query_health", lambda _path: _health())
    line = status_cmd._query_health_line(Path("."))
    assert line is not None
    assert "(avg) [[green]Excellent[/green]] · " in line
    assert "analysed" not in line


class TestStatusKeylessUpgradeNote:
    """``repowise status`` names the keyless upgrade commands, template-only (#3105)."""

    def _status_output(self, monkeypatch, tmp_path: Path, state: dict) -> str:
        import io

        from click.testing import CliRunner
        from rich.console import Console

        (tmp_path / ".repowise").mkdir()
        buf = io.StringIO()
        monkeypatch.setattr(
            status_cmd, "console", Console(file=buf, width=200, force_terminal=False)
        )
        monkeypatch.setattr(status_cmd, "load_state", lambda _p: state)
        monkeypatch.setattr(status_cmd, "load_config", lambda _p: {})
        monkeypatch.setattr(status_cmd, "db_configured", lambda: False)
        result = CliRunner().invoke(status_cmd.status_command, [str(tmp_path), "--no-workspace"])
        assert result.exit_code == 0, result.output
        return buf.getvalue()

    def test_template_only_scope_prints_the_note(self, monkeypatch, tmp_path) -> None:
        out = self._status_output(monkeypatch, tmp_path, {"docs_mode": "deterministic"})
        assert "For answers and docs, run `repowise generate`" in out
        assert "a provider key or a local model" in out

    def test_template_only_scope_names_a_signed_in_plan(self, monkeypatch, tmp_path) -> None:
        from repowise.core.index_scope import FreeRoute

        route = FreeRoute("claude_cli", "Claude Code", minutes=4)
        monkeypatch.setattr(status_cmd, "upgrade_route", lambda _repo: route)
        out = self._status_output(monkeypatch, tmp_path, {"docs_mode": "deterministic"})
        assert "`repowise generate --provider claude_cli`; it uses your Claude Code" in out
        assert "about 4 minutes" in out

    def test_note_uses_the_scopes_own_next_command(self, monkeypatch, tmp_path) -> None:
        state = {
            "docs_mode": "deterministic",
            "index_scope": {
                "content_provenance": "template",
                "search": {
                    "full_text": "available",
                    "semantic": "unavailable",
                    "next_command": "repowise reindex",
                },
            },
        }
        out = self._status_output(monkeypatch, tmp_path, state)
        assert "repowise reindex adds semantic search" in out
        assert "--embedder ..." not in out

    def test_model_backed_scope_does_not_print_it(self, monkeypatch, tmp_path) -> None:
        out = self._status_output(monkeypatch, tmp_path, {"docs_mode": "llm"})
        assert "Scope" in out
        assert "answers and docs" not in out.lower()


def test_sync_state_totals_match_the_pages_table(tmp_path: Path, monkeypatch) -> None:
    """state.json counts tombstones and only init stamps tokens; the table does neither."""
    import json

    from click.testing import CliRunner

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    (repowise_dir / "wiki.db").write_bytes(b"")
    (repowise_dir / "state.json").write_text(json.dumps({"total_pages": 12}))

    async def _pages(_path):
        return {"file_page": 7, "module_page": 3}, 4321

    monkeypatch.setattr(status_cmd, "_query_pages", _pages)
    monkeypatch.setattr(status_cmd, "_query_health_line", lambda _path: None)
    monkeypatch.setattr(status_cmd, "_load_actions", lambda _path: None)

    result = CliRunner().invoke(
        status_cmd.status_command, [str(tmp_path), "--no-workspace"], terminal_width=200
    )

    assert result.exit_code == 0, result.output
    sync = result.output.split("Pages by Type")[0]
    assert "│ 10 " in sync and "│ 12 " not in sync
    assert "4,321" in sync


def test_page_totals_leave_out_document_sections(tmp_path: Path, monkeypatch) -> None:
    """Sections serve search: init, doctor and the Docs tree do not count them as pages."""
    import json

    from click.testing import CliRunner

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    (repowise_dir / "wiki.db").write_bytes(b"")
    (repowise_dir / "state.json").write_text(json.dumps({"total_pages": 10}))

    async def _pages(_path):
        return {"file_page": 7, "module_page": 3, "document_section": 60}, 0

    monkeypatch.setattr(status_cmd, "_query_pages", _pages)
    monkeypatch.setattr(status_cmd, "_query_health", lambda _path: None)
    monkeypatch.setattr(status_cmd, "_query_health_line", lambda _path: None)
    monkeypatch.setattr(status_cmd, "_load_actions", lambda _path: None)
    monkeypatch.setattr(status_cmd, "_evidence_freshness", lambda _path: {})
    args = [str(tmp_path), "--no-workspace"]

    table = CliRunner().invoke(status_cmd.status_command, args, terminal_width=200).output
    assert "│ 70" not in table
    assert "document_section " not in table
    assert "60 document sections are kept for search and are not pages." in table

    result = CliRunner().invoke(status_cmd.status_command, [*args, "--format", "json"])
    data = json.loads(result.stdout)
    assert data["page_total"] == 10
    assert data["pages_by_type"] == {"file_page": 7, "module_page": 3}
    assert data["document_sections"] == 60


def test_sections_alone_are_no_pages_whatever_state_recorded(tmp_path: Path, monkeypatch) -> None:
    import json

    from click.testing import CliRunner

    repowise_dir = tmp_path / ".repowise"
    repowise_dir.mkdir()
    (repowise_dir / "wiki.db").write_bytes(b"")
    (repowise_dir / "state.json").write_text(json.dumps({"total_pages": 60, "total_tokens": 9}))

    async def _pages(_path):
        return {"document_section": 60}, 0

    monkeypatch.setattr(status_cmd, "_query_pages", _pages)
    monkeypatch.setattr(status_cmd, "_query_health_line", lambda _path: None)
    monkeypatch.setattr(status_cmd, "_load_actions", lambda _path: None)

    out = CliRunner().invoke(
        status_cmd.status_command, [str(tmp_path), "--no-workspace"], terminal_width=200
    ).output
    rows = {c[1].strip(): c[2].strip() for line in out.splitlines() if len(c := line.split("│")) > 3}
    assert rows["Total pages"] == "0"
    assert rows["Total tokens"] == "0"
    assert "60 document sections are kept for search and are not pages." in out


def test_health_line_leads_performance_with_the_causes_worth_fixing_now(monkeypatch) -> None:
    causes = {"now": 4, "production": 415, "all": 926, "per_10k_loc": 9.03}
    monkeypatch.setattr(
        status_cmd,
        "_query_health",
        lambda _path: _health(performance_average=9.76, performance_causes=causes),
    )
    line = status_cmd._query_health_line(Path("."))
    assert line is not None
    assert " · 4 of 415 production perf causes worth fixing now (9.7)" in line


def test_health_line_says_no_production_causes_instead_of_0_of_0(monkeypatch) -> None:
    causes = {"now": 0, "production": 0, "all": 3, "per_10k_loc": 0.5}
    monkeypatch.setattr(
        status_cmd,
        "_query_health",
        lambda _path: _health(performance_average=9.9, performance_causes=causes),
    )
    line = status_cmd._query_health_line(Path("."))
    assert line is not None
    assert "0 of 0" not in line
    assert " · no production perf causes (9.9)" in line


def test_latency_table_prints_p50_and_p90_per_tool(tmp_path: Path) -> None:
    from io import StringIO

    from rich.console import Console

    from repowise.core import mcp_latency

    assert status_cmd._latency_table(tmp_path) is None
    (tmp_path / ".repowise").mkdir()
    (tmp_path / ".repowise" / mcp_latency.LOG_FILENAME).write_text(
        "".join(f'{{"tool":"get_answer","ms":{ms},"cold":false}}\n' for ms in range(1, 11))
    )
    table = status_cmd._latency_table(tmp_path)
    assert table is not None
    out = StringIO()
    Console(file=out, width=80).print(table)
    text = out.getvalue()
    assert "get_answer" in text and "5 ms" in text and "9 ms" in text


def _lone_lancedb_store(repo: Path) -> None:
    """An index from before 0.63: a LanceDB table and no ``.repowise/vectors``."""
    legacy = repo / ".repowise" / "lancedb"
    (legacy / "wiki_pages.lance").mkdir(parents=True)
    (legacy / "wiki_pages.vector_dim").write_text("1536", encoding="ascii")


class TestStatusLegacyVectorStore:
    """An index whose only vectors are in a pre-0.63 LanceDB store says to reindex, once."""

    def _invoke(self, monkeypatch, tmp_path: Path, *args: str, legacy: bool = True):
        from click.testing import CliRunner

        (tmp_path / ".repowise").mkdir(parents=True, exist_ok=True)
        if legacy:
            _lone_lancedb_store(tmp_path)
        monkeypatch.setattr(status_cmd, "load_state", lambda _p: {"docs_mode": "llm"})
        monkeypatch.setattr(status_cmd, "load_config", lambda _p: {})
        monkeypatch.setattr(status_cmd, "db_configured", lambda: False)
        return CliRunner().invoke(
            status_cmd.status_command,
            [str(tmp_path), "--no-workspace", *args],
            terminal_width=400,
        )

    def test_text(self, monkeypatch, tmp_path) -> None:
        result = self._invoke(monkeypatch, tmp_path)
        assert result.exit_code == 0, result.output
        assert result.output.count("before 0.63") == 1
        assert "Run repowise reindex" in result.output

    def test_json(self, monkeypatch, tmp_path) -> None:
        import json

        result = self._invoke(monkeypatch, tmp_path, "--format", "json")
        assert result.exit_code == 0, result.output
        notice = json.loads(result.stdout)["legacy_vector_store"]
        assert "before 0.63" in notice and "repowise reindex" in notice

    def test_none_without_one(self, monkeypatch, tmp_path) -> None:
        import json

        result = self._invoke(monkeypatch, tmp_path, "--format", "json", legacy=False)
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["legacy_vector_store"] is None
