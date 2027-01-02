from __future__ import annotations

from repowise.core.generation.editor_files.agents_md import AgentsMdGenerator
from repowise.core.generation.editor_files.data import EditorFileData
from repowise.core.generation.editor_files.tool_table import (
    TOOL_TABLE_ROWS,
    render_tool_table,
)


def _data() -> EditorFileData:
    return EditorFileData(
        repo_name="demo-repo",
        indexed_at="2026-05-03",
        architecture_summary="A small service.",
        build_commands={"test": "pytest"},
    )


def test_agents_md_routes_tasks_to_tools() -> None:
    rendered = AgentsMdGenerator().render(_data())

    assert "Grep, Glob and Read are faster" not in rendered
    assert "call a Repowise MCP tool first (get_answer for how/where/why questions" in rendered
    assert 'get_context(targets=["<symbol>"], include=["references"])' in rendered
    assert 'get_why(targets=["<file>"])' in rendered
    # AGENTS.md readers load schemas up front and get the core tools by default.
    assert "get_risk" not in rendered
    assert "get_change_risk" not in rendered
    # Codex and other AGENTS.md readers name tools their own way.
    assert "mcp__" not in rendered
    assert "| Tool | When and why |" not in rendered


def test_call_first_opt_out_removes_only_the_agents_md_line(tmp_path, monkeypatch) -> None:
    from repowise.core.agent_steer import AGENT_STEER
    from repowise.core.generation.editor_files.claude_md import ClaudeMdGenerator

    gen = AgentsMdGenerator()
    data = _data()
    path = gen.write(tmp_path, data)
    original = path.read_text(encoding="utf-8")
    claude = ClaudeMdGenerator().render(data)
    monkeypatch.setenv("REPOWISE_NO_CALL_FIRST", "1")
    gen.write(tmp_path, data)
    assert path.read_text(encoding="utf-8") == original.replace(AGENT_STEER + "\n", "")
    assert ClaudeMdGenerator().render(data) == claude
    monkeypatch.delenv("REPOWISE_NO_CALL_FIRST")
    gen.write(tmp_path, data)
    assert path.read_text(encoding="utf-8") == original


def test_agents_md_renders_the_full_shared_tool_table() -> None:
    # With every default tool listed, AGENTS.md reaches the same tool surface as
    # CLAUDE.md: both render the single shared table from tool_table.py.
    # Asserting the whole rendered table is embedded means a future tool added
    # to the registry (and therefore to TOOL_TABLE_ROWS, which
    # test_tool_table_drift pins to the registry) fails CI here if AGENTS.md
    # ever stops rendering it.
    import dataclasses

    data = dataclasses.replace(
        _data(), sections=_data().sections | {"tools"}, mcp_tools="standard"
    )
    rendered = AgentsMdGenerator().render(data)

    assert render_tool_table() in rendered
    for signature, _row in TOOL_TABLE_ROWS.values():
        assert signature in rendered, f"AGENTS.md omits tool row: {signature}"
    # get_change_risk is the row that regressed before this guard existed.
    assert "get_change_risk" in rendered


def test_agents_md_writes_repo_root_file(tmp_path) -> None:
    written = AgentsMdGenerator().write(tmp_path, _data())

    assert written == tmp_path / "AGENTS.md"
    content = written.read_text(encoding="utf-8")
    assert "<!-- REPOWISE_AGENTS:START" in content
    assert "<!-- REPOWISE_AGENTS:END -->" in content
    assert "demo-repo" in content


def test_agents_md_preserves_user_content(tmp_path) -> None:
    target = tmp_path / "AGENTS.md"
    target.write_text("# Team Rules\n\nKeep this instruction.\n", encoding="utf-8")

    AgentsMdGenerator().write(tmp_path, _data())

    content = target.read_text(encoding="utf-8")
    assert "Keep this instruction." in content
    assert content.count("<!-- REPOWISE_AGENTS:START") == 1


def test_agents_md_replaces_only_managed_section(tmp_path) -> None:
    gen = AgentsMdGenerator()
    marker_start = gen.MARKER_START_FMT.format(tag=gen.marker_tag)
    marker_end = gen.MARKER_END_FMT.format(tag=gen.marker_tag)
    target = tmp_path / "AGENTS.md"
    target.write_text(
        f"# Team Rules\n\nKeep this.\n\n{marker_start}\nold managed text\n{marker_end}\n",
        encoding="utf-8",
    )

    gen.write(tmp_path, _data())

    content = target.read_text(encoding="utf-8")
    assert "Keep this." in content
    assert "old managed text" not in content
    assert "demo-repo" in content


def test_a_write_with_nothing_new_leaves_the_file_alone(tmp_path) -> None:
    generator = AgentsMdGenerator()
    target = generator.write(tmp_path, _data())
    first = target.stat().st_mtime_ns
    import os

    os.utime(target, ns=(first - 10_000_000_000, first - 10_000_000_000))
    old = target.stat().st_mtime_ns

    generator.write(tmp_path, _data())

    assert target.stat().st_mtime_ns == old


def test_agents_md_says_updated_only_when_the_file_changed(tmp_path, monkeypatch) -> None:
    import io

    from rich.console import Console

    from repowise.cli.editor_integrations import codex

    async def write(repo_path):
        AgentsMdGenerator().write(repo_path, _data())

    monkeypatch.setattr(codex, "_write_agents_md_async", write)
    out = io.StringIO()
    console = Console(file=out, width=120)

    codex.maybe_generate_agents_md(console, tmp_path, agents_md=True)
    assert "AGENTS.md updated" in out.getvalue()

    out.truncate(0)
    out.seek(0)
    codex.maybe_generate_agents_md(console, tmp_path, agents_md=True)
    assert "updated" not in out.getvalue()
