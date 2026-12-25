"""`repowise changes list` and `show` against a real local index."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from click.testing import CliRunner

from repowise.cli.commands.changes_cmd import changes_group
from repowise.cli.helpers import run_async

HEAD = "c" * 40


async def _store(repo_path: Path) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
        upsert_repository,
    )
    from repowise.core.persistence.crud import upsert_changes

    (repo_path / ".repowise").mkdir(exist_ok=True)
    engine = create_engine(
        f"sqlite+aiosqlite:///{(repo_path / '.repowise' / 'wiki.db').as_posix()}"
    )
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            repo = await upsert_repository(session, name="repo", local_path=str(repo_path))
            await upsert_changes(
                session,
                repo.id,
                [
                    {
                        "change_id": "pr-5",
                        "identity_kind": "pr",
                        "identity_value": "5",
                        "shape": "squash",
                        "forge": "github",
                        "forge_ref": "#5",
                        "title": "fix: crash (#5)",
                        "merged_at": datetime(2026, 3, 1, tzinfo=UTC),
                        "head_sha": HEAD,
                        "commit_shas_json": json.dumps([HEAD]),
                        "files_json": json.dumps([{"path": "a.py", "added": 1, "deleted": 2}]),
                        "files_changed": 1,
                        "lines_added": 1,
                        "lines_deleted": 2,
                        "category": "fix",
                        "metadata_source": "git",
                    }
                ],
            )
    finally:
        await engine.dispose()


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    run_async(_store(root))
    return root


def test_list_and_show_formats(tmp_path):
    root = _repo(tmp_path)
    runner = CliRunner()

    listed = runner.invoke(changes_group, ["list", "--path", str(root), "--format", "json"])
    assert listed.exit_code == 0, listed.output
    data = json.loads(listed.output)
    assert data["total"] == 1 and data["changes"][0]["id"] == "pr-5"
    assert "files" not in data["changes"][0]

    table = runner.invoke(changes_group, ["list", "--path", str(root)])
    assert table.exit_code == 0 and "#5" in table.output

    shown = json.loads(
        runner.invoke(
            changes_group, ["show", "pr-5", "--path", str(root), "--format", "json"]
        ).output
    )
    assert shown["schema_version"] == 1 and shown["files"][0]["path"] == "a.py"

    statement = json.loads(
        runner.invoke(
            changes_group, ["show", HEAD[:8], "--path", str(root), "--format", "in-toto"]
        ).output
    )
    assert statement["_type"] == "https://in-toto.io/Statement/v1"
    assert statement["subject"] == [{"name": HEAD, "digest": {"gitCommit": HEAD}}]
    assert statement["predicateType"] == "https://repowise.dev/ChangeRecord/v1"

    missing = runner.invoke(changes_group, ["show", "pr-9", "--path", str(root)])
    assert missing.exit_code == 1


def test_no_index_exits_non_zero(tmp_path):
    root = tmp_path / "bare"
    (root / ".git").mkdir(parents=True)
    result = CliRunner().invoke(changes_group, ["list", "--path", str(root)])
    assert result.exit_code == 1 and "No index" in result.output


def test_no_index_format_json_outputs_error_object(tmp_path):
    root = tmp_path / "bare"
    (root / ".git").mkdir(parents=True)
    result = CliRunner().invoke(changes_group, ["list", "--path", str(root), "--format", "json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    assert "error" in data
    assert "No index found" in data["error"]


def test_show_unknown_change_format_json_outputs_error_object(tmp_path):
    root = _repo(tmp_path)
    for fmt in ("json", "in-toto"):
        result = CliRunner().invoke(
            changes_group,
            ["show", "pr-999", "--path", str(root), "--no-evidence", "--format", fmt],
        )
        assert result.exit_code == 1, result.output
        assert json.loads(result.output) == {
            "error": "No change 'pr-999' in the index."
        }


def test_show_unknown_change_table_output_is_unchanged(tmp_path):
    root = _repo(tmp_path)
    result = CliRunner().invoke(
        changes_group, ["show", "pr-999", "--path", str(root), "--no-evidence"]
    )
    assert result.exit_code == 1
    assert "No change 'pr-999' in the index." in result.output


def _fake_evidence(monkeypatch):
    """Stand in for the review: these tests are about the command, not the evidence."""
    from repowise.core.changes import collect
    from repowise.core.changes.evidence import ChangeEvidence, EvidenceItem

    calls: list[str] = []

    async def _evidence(session, repo_id, root, row, *, refresh=False, key=None, catalog=None):
        calls.append(row.change_id)
        return ChangeEvidence(
            change_id=row.change_id,
            revspec=row.head_sha,
            generated_at="2026-10-14T00:00:00+00:00",
            items=[
                EvidenceItem(
                    "owners",
                    "Declared owners",
                    "attention",
                    "declared",
                    ["@core"],
                    [],
                    "CODEOWNERS",
                ),
                EvidenceItem(
                    "risk_score",
                    "Diff size rank",
                    "ok",
                    "measured",
                    {"percentile": 40.0},
                    [],
                    "change risk",
                ),
            ],
        )

    async def _build(session, repo_id, root, row, **_k):
        return await _evidence(session, repo_id, root, row)

    monkeypatch.setattr(collect, "change_evidence", _evidence)
    monkeypatch.setattr(collect, "build_stored_evidence", _build)
    return calls


def test_show_carries_the_checklist_unless_asked_not_to(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    calls = _fake_evidence(monkeypatch)
    runner = CliRunner()

    shown = json.loads(
        runner.invoke(
            changes_group, ["show", "pr-5", "--path", str(root), "--format", "json"]
        ).output
    )
    assert shown["evidence"]["schema_version"] == 1
    assert [i["kind"] for i in shown["evidence"]["items"]] == ["owners", "risk_score"]

    table = runner.invoke(changes_group, ["show", "pr-5", "--path", str(root)])
    assert (
        table.exit_code == 0
        and "Evidence checklist" in table.output
        and "attention" in table.output
    )

    bare = json.loads(
        runner.invoke(
            changes_group,
            ["show", "pr-5", "--path", str(root), "--format", "json", "--no-evidence"],
        ).output
    )
    assert "evidence" not in bare and calls == ["pr-5", "pr-5"]


def test_export_windows_and_formats(tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _fake_evidence(monkeypatch)
    runner = CliRunner(mix_stderr=False)

    inside = runner.invoke(
        changes_group,
        ["export", "--path", str(root), "--since", "2026-02-01", "--until", "2026-04-01"],
    )
    assert inside.exit_code == 0, inside.output
    records = [json.loads(line) for line in inside.stdout.splitlines()]
    assert "evidence 1/1: pr-5" in inside.stderr
    assert [c["id"] for c in records] == ["pr-5"]
    assert records[0]["evidence"]["items"][0]["kind"] == "owners"

    outside = runner.invoke(changes_group, ["export", "--path", str(root), "--since", "2026-03-02"])
    assert outside.exit_code == 0 and outside.stdout == ""

    csv_out = runner.invoke(changes_group, ["export", "--path", str(root), "--format", "csv"])
    lines = csv_out.stdout.strip().splitlines()
    assert lines[0] == "change_id,merged_at,title,kind,label,status,basis,value,source"
    assert (
        lines[1].startswith("pr-5,2026-03-01")
        and ",owners,Declared owners,attention,declared," in lines[1]
    )
    assert len(lines) == 3


async def _keep_checklist(repo_path: Path, status: str) -> None:
    from repowise.core.changes.collect import save_evidence
    from repowise.core.changes.evidence import ChangeEvidence, EvidenceItem
    from repowise.core.persistence import create_engine, create_session_factory, get_session
    from repowise.core.persistence.crud import get_repository_by_path

    engine = create_engine(
        f"sqlite+aiosqlite:///{(repo_path / '.repowise' / 'wiki.db').as_posix()}"
    )
    try:
        async with get_session(create_session_factory(engine)) as session:
            repo = await get_repository_by_path(session, str(repo_path))
            evidence = ChangeEvidence(
                change_id="pr-5",
                revspec=HEAD,
                generated_at="2026-10-14T00:00:00+00:00",
                items=[
                    EvidenceItem("owners", "Declared owners", status, "declared", None, [], "test")
                ],
            )
            await save_evidence(session, repo.id, "pr-5", evidence)
    finally:
        await engine.dispose()


def test_list_needs_attention_reads_kept_checklists_only(tmp_path):
    root = _repo(tmp_path)
    runner = CliRunner()
    args = ["list", "--path", str(root), "--format", "json", "--needs-attention"]

    # No checklist kept yet: nothing is listed, and nothing is built.
    assert json.loads(runner.invoke(changes_group, args).output)["total"] == 0
    run_async(_keep_checklist(root, "ok"))
    assert json.loads(runner.invoke(changes_group, args).output)["total"] == 0
    run_async(_keep_checklist(root, "attention"))
    flagged = json.loads(runner.invoke(changes_group, args).output)
    assert flagged["total"] == 1 and flagged["changes"][0]["id"] == "pr-5"
    features = json.loads(runner.invoke(changes_group, [*args, "--category", "feature"]).output)
    assert features["total"] == 0


def test_outcomes_read_in_their_words_and_never_as_a_cause():
    from repowise.cli.commands.changes_cmd import outcome_lines

    item = {
        "kind": "outcomes",
        "status": "attention",
        "details": [
            {
                "kind": "revert",
                "sha": "b" * 40,
                "change_id": "pr-9",
                "evidence": 'Revert "x"',
                "in_force": False,
            },
            {
                "kind": "fix_reference",
                "sha": "c" * 40,
                "change_id": None,
                "evidence": "regression from #5",
            },
            {
                "kind": "file_fix_rate",
                "files": 4,
                "files_fixed": 1,
                "days": 30,
                "window_complete": False,
            },
        ],
    }
    assert outcome_lines(item) == [
        f'reverted by pr-9 ({"b" * 12}) (no longer in force): Revert "x"',
        f'referenced as the cause by a later fix, {"c" * 12} (their words): "regression from #5"',
        "files later received fixes: 1 of 4 within 30 days (window still open)",
    ]
    rate_only = {**item, "details": item["details"][2:]}
    assert outcome_lines(rate_only)[0].startswith("no later commit in this history reverts")
    assert not any("caused" in line for line in outcome_lines(item) + outcome_lines(rate_only))


def test_csv_cells_that_open_as_formulas_are_quoted():
    import csv
    import io

    from repowise.cli.commands.changes_cmd import _csv_rows

    record = {
        "id": "pr-1",
        "merged_at": None,
        "title": '=HYPERLINK("http://x")',
        "evidence": {
            "items": [
                {
                    "kind": "outcomes",
                    "label": "@label",
                    "status": "ok",
                    "basis": "declared",
                    "value": -1,
                    "source": "+git",
                }
            ]
        },
    }
    (row,) = csv.reader(io.StringIO(_csv_rows(record)))
    assert row[2] == '\'=HYPERLINK("http://x")' and row[4] == "'@label"
    assert row[7] == "'-1" and row[8] == "'+git" and row[0] == "pr-1"


def test_init_commit_limit_above_the_config_gives_matching_commit_and_change_counts(
    tmp_path, monkeypatch
):
    from repowise.cli.commands.init_cmd import init_command

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    root = tmp_path / "repo"
    root.mkdir()
    env = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(root)], check=True)
    for i in range(30):
        (root / f"f{i % 5}.py").write_text(f"x = {i}\n")
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), *env, "commit", "-qm", f"c{i}"], check=True)
    (root / ".repowise").mkdir()
    (root / ".repowise" / "config.yaml").write_text("commit_limit: 10\n")

    result = CliRunner().invoke(
        init_command,
        [str(root), "--commit-limit", "30", "--no-editor-setup", "--no-prose", "-y"],
    )
    assert result.exit_code == 0, result.output

    with sqlite3.connect(root / ".repowise" / "wiki.db") as db:
        counts = [
            db.execute(f"select count(*) from {table}").fetchone()[0]
            for table in ("git_commits", "changes", "change_commits")
        ]
    assert counts == [30, 30, 30]


def test_structure_lines_put_what_may_break_first():
    from repowise.cli.commands.changes_cmd import structure_lines

    item = {
        "details": [
            {"kind": "file", "status": "renamed", "path": "b.py", "from": "a.py"},
            {"kind": "dependency", "change": "added", "name": "httpx", "ecosystem": "pypi",
             "manifest": "pyproject.toml", "dev": False},
            {"kind": "link", "from": "web/x.py", "to": "lib/y.py",
             "from_component": "web", "to_component": "lib"},
            {"kind": "api", "change": "signature", "symbol_id": "lib/y.py::f",
             "reason": "added the required `b`"},
            {"kind": "note", "fact": "api", "reason": "over the 200-file ceiling"},
        ]
    }
    assert structure_lines(item) == [
        "may break: lib/y.py::f signature changed (added the required `b`)",
        "file renamed: b.py (from a.py)",
        "dependency added: httpx [pypi, pyproject.toml]",
        "new link web -> lib: web/x.py imports lib/y.py",
        "api: over the 200-file ceiling",
    ]


def test_brief_prints_themes_shape_and_what_might_break():
    from repowise.core.changes.brief_text import brief_lines

    out = {
        "window": {"kind": "7d", "since": "2026-03-03T00:00:00+00:00", "until": "2026-03-10T00:00:00+00:00",
                   "changes": 3, "production_changes": 2, "components_touched": 2},
        "depth": "plain",
        "themes": [{"component": "api", "title": "HTTP API", "signals": {"lines": 1200, "changes": 2, "breaking": 1},
                    "changes": [{"id": "pr-7", "title": "feat: ranges", "headline": "Downloads resume"}]}],
        "might_break": [{"change_id": "pr-7", "symbol": "get", "path": "api/routes.py", "change": "removed"}],
        "shape": {"files": {"added": 1, "removed": 0, "renamed": 0}, "files_added": [],
                  "dependencies": [{"change": "added", "name": "httpx"}], "links": [], "links_total": 0},
        "other_changes": 1,
    }
    lines = brief_lines(out)
    assert lines[0] == "What changed in the 7 days to 2026-03-10: 3 changes, 2 to production code, 2 components."
    assert "1. HTTP API: 1,200 production lines, 2 changes, 1 removed or changed public declaration" in lines
    assert "     pr-7  Downloads resume" in lines  # plain reads the headline
    assert "     pr-7  get in api/routes.py removed" in lines
    assert "     Dependencies: added httpx" in lines
    assert any(line.startswith("Shape: 1 new production file,") for line in lines)
    out["stories"] = [{"title": "Resolve calls by type", "change_count": 7,
                       "changes": [{"id": f"pr-{i}", "ref": f"#{i}"} for i in range(1, 8)]}]
    assert "  Resolve calls by type: 7 changes (#1, #2, #3, #4, #5 and 2 more)" in brief_lines(out)
    out["depth"], out["might_break"] = "technical", []
    lines = brief_lines(out)
    assert "     pr-7  feat: ranges" in lines
    assert "     Nothing measured removes or breaks a public declaration." in lines
    assert not any("structure of" in line for line in lines)


def test_brief_says_when_the_structure_is_not_read():
    from repowise.core.changes.brief_text import brief_lines

    out = {
        "window": {"kind": "7d", "since": "2026-03-03T00:00:00+00:00", "until": "2026-03-10T00:00:00+00:00",
                   "changes": 40, "production_changes": 38, "components_touched": 3},
        "depth": "plain",
        "themes": [],
        "might_break": [],
        "shape": {"files": {"added": 0, "removed": 0, "renamed": 0}, "files_added": [],
                  "dependencies": [], "links": [], "links_total": 0},
        "other_changes": 0,
        "coverage": {"changes": 40, "structure_read": 0, "structure_pending": 34,
                     "structure_failed": 2, "summaries": 0},
    }
    lines = brief_lines(out)
    assert lines[-2:] == [
        "The structure of 34 larger changes is not read yet, so these counts may grow.",
        "The structure of 2 changes could not be read, so its facts are unknown.",
    ]


def test_brief_text_links_with_href_and_says_an_uncertain_change_as_possible():
    from repowise.core.changes.brief_text import brief_lines, show_refs

    out = {
        "window": {"kind": "7d", "since": "2026-03-03T00:00:00+00:00", "until": "2026-03-10T00:00:00+00:00",
                   "changes": 1, "production_changes": 1, "components_touched": 1},
        "depth": "technical",
        "themes": [{"component": "api", "title": None, "root": "src/api", "signals": {"lines": 3},
                    "changes": [{"id": "pr-7", "ref": "#7", "title": "feat: ranges", "headline": None}]}],
        "might_break": [{"change_id": "pr-7", "ref": "#7", "symbol": "get", "qualified": "Api.get",
                         "path": "api/routes.py", "change": "signature", "certainty": "uncertain"}],
        "shape": {"files": {"added": 0, "removed": 0, "renamed": 0}, "files_added": [],
                  "dependencies": [], "links": [], "links_total": 0},
        "other_changes": 0,
    }
    assert "     #7  Api.get in api/routes.py: possible change, not confirmed" in brief_lines(out)
    # A rebuilt store is said apart from rewritten history, and a capped list says what is left.
    rebuilt = {**out, "window": {**out["window"], "kind": "since", "history_reset": True, "history_rebuilt": True}}
    assert any(line.startswith("The index was rebuilt") for line in brief_lines(rebuilt))
    assert "     and 4 more" in brief_lines({**out, "might_break_total": 5})
    # A removal the comparison could not confirm is possible too, with its reason.
    moved = {**out["might_break"][0], "change": "removed", "reason": "moved to api/v2.py"}
    assert (
        "     #7  Api.get in api/routes.py: possible removal, not confirmed (moved to api/v2.py)"
        in brief_lines({**out, "might_break": [moved]})
    )

    def href(kind, item):
        return {"change": f"https://x/c/{item.get('ref')}", "component": "https://x/m/api", "file": None}[kind]

    linked = brief_lines(out, href)
    assert "1. [api](https://x/m/api): 3 production lines" in linked
    assert "     [#7](https://x/c/#7)  feat: ranges" in linked
    assert "     [#7](https://x/c/#7)  Api.get in api/routes.py: possible change, not confirmed" in linked
    assert show_refs("a [pr-7]", {"pr-7": "#7"}, href) == "a [#7](https://x/c/#7)"
    odd = {**out["might_break"][0], "path": "src/a].py"}
    assert "[src/a\\].py](https://x/f%28a%29)" in brief_lines(
        {**out, "might_break": [odd]}, lambda kind, item: "https://x/f(a)" if kind == "file" else None
    )[-1]


def test_a_story_line_says_its_share_and_main_thread():
    from repowise.core.changes.brief_text import story_lines

    changes = [{"id": f"pr-{i}", "title": "t", "ref": f"#{i}"} for i in range(7)]
    why = "7 of 40 changes (18%), 5 of them on “resolve calls”."
    story = {"title": "Ingestion", "change_count": 7, "changes": changes, "why": why}
    assert story_lines([story]) == [
        "Main stories:",
        "  Ingestion: 7 of 40 changes (18%), 5 of them on “resolve calls” (#0, #1, #2, #3, #4 and 2 more)",
    ]
