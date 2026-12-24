"""A bounded template refresh leaves a recoverable wiki between runs."""

from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import command, deterministic
from repowise.cli.helpers import run_async
from repowise.core.generation import ContextAssembler, GenerationConfig, PageGenerator
from repowise.core.generation.page_generator import PriorPage
from repowise.core.ingestion.graph import GraphBuilder
from repowise.core.ingestion.models import RepoStructure
from repowise.core.ingestion.parser import ASTParser
from repowise.core.ingestion.traverser import FileTraverser
from repowise.core.providers.llm.template import TemplateProvider


def _repository(tmp_path: Path):
    for name in ("a", "b", "c"):
        (tmp_path / f"{name}.py").write_text(
            f'"""Public {name} operations."""\n'
            f'def {name}(value):\n    """Transform the input. Return its new value."""\n'
            '    result = value + 1\n    return result\n'
        )
    builder, parser = GraphBuilder(), ASTParser()
    parsed, source = [], {}
    for info in FileTraverser(tmp_path).traverse():
        data = Path(info.abs_path).read_bytes()
        item = parser.parse_file(info, data)
        builder.add_file(item)
        parsed.append(item)
        source[info.path] = data
    builder.build()
    structure = RepoStructure(
        is_monorepo=False, packages=[], root_language_distribution={"python": 1.0},
        total_files=3, total_loc=15, entry_points=[],
    )
    return parsed, source, builder, structure


def _render(tmp_path: Path, prior: dict, *, budget: int, changed=(), stats=None, cap=None,
            git_meta=None, template_changed=False, **options):
    parsed, source, builder, structure = _repository(tmp_path)
    config = GenerationConfig(deterministic=True, max_concurrency=1, enable_onboarding=False,
                              max_file_pages=cap)
    generator = PageGenerator(
        TemplateProvider(), ContextAssembler(config), config, prior_pages=prior,
    )
    return run_async(generator.generate_all(
        parsed, source, builder, structure, tmp_path.name,
        render_budget=budget, changed_paths=set(changed), render_stats=stats,
        git_meta_map=git_meta, template_changed=template_changed, **options,
    ))


def _remember(prior: dict, pages: list) -> None:
    for page in pages:
        prior[page.page_id] = PriorPage(
            source_hash=page.source_hash, model_name="", content=page.content,
            metadata=dict(page.metadata), provider_name="template", freshness_status="fresh",
        )


def test_cli_accepts_positive_page_budget(monkeypatch):
    captured = {}
    monkeypatch.setattr(command, "run_update", lambda **kw: captured.update(kw))
    result = CliRunner().invoke(command.update_command, ["--render-budget", "2"])
    assert result.exit_code == 0, result.output
    assert captured["render_budget"] == 2
    assert CliRunner().invoke(command.update_command, ["--render-budget", "0"]).exit_code == 2


def _refusal_reason(*args) -> str:
    result = CliRunner().invoke(
        command.update_command, [*args, "--render-budget", "2"], standalone_mode=False
    )
    return result.exception.reason


@pytest.mark.parametrize("flag", ["--full", "--defer-docs"])
def test_budget_is_refused_with_a_flag_that_skips_batches(tmp_path, flag):
    assert _refusal_reason(str(tmp_path), flag) == "invalid_render_budget"
    assert not (tmp_path / ".repowise").exists()


def test_budget_is_refused_for_a_workspace(tmp_path, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(command, "_resolve_target", lambda opts: SimpleNamespace(is_workspace=True))
    assert _refusal_reason(str(tmp_path), "--workspace") == "render_budget_needs_one_repo"
    assert not (tmp_path / ".repowise").exists()


@pytest.mark.parametrize(
    ("docs_mode", "flag"), [("llm", "--index-only"), ("deterministic", "--docs")]
)
def test_budget_is_refused_without_a_wiki_built_from_code(tmp_path, monkeypatch, docs_mode, flag):
    from repowise.cli.helpers import load_state, release_update_lock, save_state

    from ._real_call_guard import guard_real_calls
    from .test_update_reconciles_stale_pages import _repo_at_head, _seed, _state_at

    repo, head = _repo_at_head(tmp_path)
    run_async(_seed(repo, {"foo.py": "stale"}))
    _state_at(repo, head)
    save_state(repo, {**load_state(repo), "docs_mode": docs_mode})
    before = load_state(repo)
    guard_real_calls(monkeypatch, allow_git=True)
    try:
        reason = _refusal_reason(str(repo), "--no-workspace", flag)
    finally:
        release_update_lock(repo)
    assert reason == "render_budget_needs_template_wiki"
    assert load_state(repo) == before


def test_budget_prioritizes_changed_sources_and_resumes_without_repeating(tmp_path):
    prior, stats = {}, {}
    first = _render(tmp_path, prior, budget=1, changed={"c.py"}, stats=stats)
    assert len(first) == 1
    assert first[0].target_path.split("::", 1)[0] == "c.py"
    assert stats["render_backlog"] > 0
    _remember(prior, first)
    seen = {first[0].page_id}
    for _ in range(12):
        batch = _render(tmp_path, prior, budget=1, stats=stats)
        assert len(batch) <= 1
        assert not seen.intersection(page.page_id for page in batch)
        seen.update(page.page_id for page in batch)
        _remember(prior, batch)
        if stats["render_backlog"] == 0:
            break
    assert stats["render_backlog"] == 0
    assert _render(tmp_path, prior, budget=1) == []


def test_the_generator_refuses_a_budget_below_one(tmp_path):
    with pytest.raises(ValueError, match="positive deterministic page budget"):
        _render(tmp_path, {}, budget=0)


def test_a_finished_batch_completes_its_job(tmp_path):
    from repowise.core.generation.job_system import JobSystem

    jobs = JobSystem(tmp_path / ".repowise" / "jobs")
    pages = _render(tmp_path, {}, budget=1, job_system=jobs)
    [job] = jobs.list_jobs()
    assert job.status == "completed"
    assert job.completed_page_ids == [page.page_id for page in pages]


def test_a_stub_standing_in_for_a_failed_page_is_not_committed(tmp_path, monkeypatch):
    from repowise.core.generation.models import STUB_FALLBACK_ERROR
    from repowise.core.generation.page_generator.orchestrate import _GenerationRun

    original = _GenerationRun.run_level

    async def fall_back(run, named_coros, level):
        async def stub(coro):
            page = await coro
            page.metadata[STUB_FALLBACK_ERROR] = "renderer unavailable"
            return page

        return await original(run, [(pid, stub(coro)) for pid, coro in named_coros], level)

    monkeypatch.setattr(_GenerationRun, "run_level", fall_back)
    committed, warnings = [], []
    pages = _render(tmp_path, {}, budget=1, on_page_ready=committed.append,
                    on_warning=warnings.append)
    assert pages == committed == []
    assert any("renderer unavailable" in warning for warning in warnings)


def test_saved_file_cap_still_applies(tmp_path):
    pages = _render(tmp_path, {}, budget=100, cap=1)
    assert sum(page.page_type == "file_page" for page in pages) == 1


def test_template_upgrade_does_not_reuse_old_revision(tmp_path, monkeypatch):
    prior = {}
    _remember(prior, _render(tmp_path, prior, budget=100))
    assert _render(tmp_path, prior, budget=1) == []
    from repowise.core.generation.page_generator import structural
    monkeypatch.setattr(structural, "STRUCTURAL_GENERATION_VERSION", "changed")
    stats = {}
    assert len(_render(tmp_path, prior, budget=1, stats=stats)) == 1
    assert stats["render_backlog"] > 0


def test_changed_history_refreshes_template_content_with_unchanged_source(tmp_path):
    prior = {}
    _remember(prior, _render(tmp_path, prior, budget=100))
    pages = _render(tmp_path, prior, budget=100, git_meta={
        "a.py": {"commit_count_total": 7, "bug_fix_count": 2, "bus_factor": 1},
    })
    assert "file_page:a.py" in {page.page_id for page in pages}
    _remember(prior, pages)
    assert _render(tmp_path, prior, budget=100, git_meta={
        "a.py": {"commit_count_total": 7, "bug_fix_count": 2, "bus_factor": 1},
    }) == []


def test_a_fresh_page_rendered_outside_a_budget_run_is_current(tmp_path):
    """A page the budget planner has never recorded is not stale by itself.

    ``render_revision`` is written only by a budget run, so every page a full
    ``init`` or an ordinary ``update`` rendered stores no record. Reading that
    absence as stale marked the whole template wiki stale on the first budget
    run and re-rendered it in batches.
    """
    prior = {}
    _remember(prior, _render(tmp_path, prior, budget=100))
    for page in prior.values():
        page.metadata.pop("render_revision", None)
    assert _render(tmp_path, prior, budget=1) == []


def test_a_template_change_still_refreshes_a_page_without_a_record(tmp_path):
    """The template's own change keeps its one regeneration schedule."""
    prior = {}
    _remember(prior, _render(tmp_path, prior, budget=100))
    for page in prior.values():
        page.metadata.pop("render_revision", None)
    assert _render(tmp_path, prior, budget=1, template_changed=True)


def test_budget_preserves_model_written_page(tmp_path):
    prose = PriorPage(source_hash="paid", model_name="model", content="Reviewed prose",
                      provider_name="model", freshness_status="fresh")
    pages = _render(tmp_path, {"file_page:a.py": prose}, budget=100)
    assert "file_page:a.py" not in {page.page_id for page in pages}


def test_empty_modules_do_not_keep_the_backlog_alive(tmp_path, monkeypatch):
    from repowise.core.generation.page_generator import levels

    original = levels._is_empty_module
    monkeypatch.setattr(levels, "_is_empty_module", lambda *args: True)
    prior, stats = {}, {}
    for _ in range(12):
        batch = _render(tmp_path, prior, budget=1, stats=stats)
        _remember(prior, batch)
        if stats["render_backlog"] == 0:
            break
    assert stats["render_backlog"] == 0
    assert not any(pid.startswith("module_page:") for pid in stats["render_page_ids"])
    monkeypatch.setattr(levels, "_is_empty_module", original)


def test_failed_unbudgeted_continuation_retains_pending_state(tmp_path, monkeypatch):
    from repowise.cli.helpers import load_state, release_update_lock, save_state

    from ._real_call_guard import guard_real_calls
    from .test_update_reconciles_stale_pages import _repo_at_head, _seed, _state_at

    repo, head = _repo_at_head(tmp_path)
    run_async(_seed(repo, {"foo.py": "stale"}))
    _state_at(repo, head)
    state = load_state(repo)
    stamp = state["renderer_fingerprint"]
    state["pending_render_pages"] = 2
    save_state(repo, state)
    guard_real_calls(monkeypatch, allow_git=True)

    def fail_render(*args, **kwargs):
        kwargs["degraded"].append("Template rendering failed")
        return []

    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", fail_render)
    try:
        result = CliRunner().invoke(command.update_command, [
            str(repo), "--no-workspace", "--index-only",
        ])
    finally:
        release_update_lock(repo)
    assert result.exit_code == 0, result.output
    state = load_state(repo)
    assert state["pending_render_pages"] == 2
    assert state["renderer_fingerprint"] == stamp


@pytest.mark.parametrize(("flags", "pending"), [(["--render-budget", "1"], None), ([], 2)])
def test_unreadable_git_history_leaves_the_change_for_the_next_update(
    tmp_path, monkeypatch, flags, pending
):
    """The changed file's page is neither rendered nor stale, so the run must not advance."""
    import sqlite3

    from repowise.cli.helpers import load_state, release_update_lock, save_state

    from ._real_call_guard import guard_real_calls
    from .test_update_reconciles_stale_pages import _git, _repo_at_head, _seed, _state_at

    repo, _ = _repo_at_head(tmp_path)
    (repo / "bar.py").write_text("def bar():\n    return 1\n")
    _git(repo, "add", "bar.py")
    _git(repo, "commit", "-q", "-m", "second file")
    head = _git(repo, "rev-parse", "HEAD")
    run_async(_seed(repo, {"foo.py": "fresh", "bar.py": "fresh"}))
    _state_at(repo, head)
    if pending:
        save_state(repo, {**load_state(repo), "pending_render_pages": pending})
    (repo / "foo.py").write_text("def renamed():\n    return 2\n")
    _git(repo, "commit", "-q", "-am", "change")
    guard_real_calls(monkeypatch, allow_git=True)

    def update(*args):
        try:
            return CliRunner().invoke(
                command.update_command, [str(repo), "--no-workspace", "--index-only", *args]
            )
        finally:
            release_update_lock(repo)

    async def unreadable(*args):
        return None

    with monkeypatch.context() as broken:
        broken.setattr(deterministic, "_load_git_meta", unreadable)
        failed = update(*flags)
    assert failed.exit_code != 0
    state = load_state(repo)
    assert state["last_sync_commit"] == state["last_docs_commit"] == head
    assert state.get("pending_render_pages") == pending

    result = update("--render-budget", "50")
    assert result.exit_code == 0, result.output
    with sqlite3.connect(repo / ".repowise" / "wiki.db") as db:
        row = db.execute(
            "SELECT content, freshness_status FROM wiki_pages WHERE id = 'file_page:foo.py'"
        ).fetchone()
    assert "renamed" in row[0]
    assert row[1] == "fresh"


def test_unbudgeted_update_keeps_docs_current_after_embedding_warning(tmp_path, monkeypatch):
    from repowise.cli.helpers import load_state, release_update_lock

    from ._real_call_guard import guard_real_calls
    from .test_update_reconciles_stale_pages import _git, _repo_at_head, _seed, _state_at

    repo, head = _repo_at_head(tmp_path)
    run_async(_seed(repo, {"foo.py": "fresh"}))
    _state_at(repo, head)
    (repo / "foo.py").write_text("def foo():\n    return 2\n")
    _git(repo, "add", "foo.py")
    _git(repo, "commit", "-q", "-m", "change")
    new_head = _git(repo, "rev-parse", "HEAD")
    original = deterministic.regenerate_deterministic_pages

    def warn_after_render(*args, **kwargs):
        pages = original(*args, **kwargs)
        kwargs["degraded"].append("Embedding failed for a page")
        return pages

    guard_real_calls(monkeypatch, allow_git=True)
    monkeypatch.setattr(deterministic, "regenerate_deterministic_pages", warn_after_render)
    try:
        result = CliRunner().invoke(command.update_command, [
            str(repo), "--no-workspace", "--index-only",
        ])
    finally:
        release_update_lock(repo)
    assert result.exit_code == 0, result.output
    assert load_state(repo)["last_docs_commit"] == new_head


def test_checkpointed_pages_have_related_links_and_preserve_tour_links(tmp_path):
    import json

    parsed, source, builder, structure = _repository(tmp_path)
    kg_path = tmp_path / ".repowise" / "knowledge-graph.json"
    kg_path.parent.mkdir()
    kg_path.write_text(json.dumps({"tour": [
        {"nodeIds": ["file:a.py", "file:b.py"]},
        {"nodeIds": ["file:c.py"], "wikiPageIds": ["file_page:c.py"]},
    ]}))
    config = GenerationConfig(deterministic=True, max_concurrency=1,
                              enable_onboarding=False, file_pages_only=True)
    prior = {"file_page:c.py": PriorPage(
        source_hash="", model_name="", content="Saved page", provider_name="template",
    )}
    generator = PageGenerator(TemplateProvider(), ContextAssembler(config), config,
                              prior_pages=prior)
    committed = []

    def checkpoint(page):
        assert "related_pages" in page.metadata
        assert page.metadata["related_pages"]
        committed.append(page.page_id)
        tours = json.loads(kg_path.read_text())["tour"]
        assert set(committed) <= set(tours[0]["wikiPageIds"])
        assert tours[1]["wikiPageIds"] == ["file_page:c.py"]

    pages = run_async(generator.generate_all(
        parsed, source, builder, structure, tmp_path.name, repo_path=tmp_path,
        render_budget=2, only_page_ids={"file_page:a.py", "file_page:b.py"},
        on_page_ready=checkpoint,
    ))
    assert {page.page_id for page in pages} == {"file_page:a.py", "file_page:b.py"}


@pytest.mark.parametrize("language", ["en", "de"])
@pytest.mark.parametrize("saved_prose", [False, True])
def test_checkpointed_related_titles_survive_saved_batch_resume(tmp_path, language, saved_prose):
    import json
    import sqlite3

    from .test_update_reconciles_stale_pages import _seed

    parsed, source, builder, structure = _repository(tmp_path)
    config = GenerationConfig(deterministic=True, max_concurrency=1,
                              enable_onboarding=False, language=language)
    generator = PageGenerator(TemplateProvider(), ContextAssembler(config), config,
                              language=language)
    expected = {page.page_id: page.title for page in run_async(generator.generate_all(
        parsed, source, builder, structure, tmp_path.name,
    ))}
    (tmp_path / ".repowise").mkdir()
    run_async(_seed(tmp_path, {name: "stale" for name in source}))
    if saved_prose:
        expected.pop("file_page:b.py")
        with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
            db.execute("UPDATE wiki_pages SET title=?, provider_name=?, freshness_status=? "
                       "WHERE id=?", ("Reviewed B", "model", "fresh", "file_page:b.py"))
    committed = set()
    related_targets = set()
    for _ in range(len(expected) + 1):
        stats, degraded = {}, []
        pages = deterministic.regenerate_deterministic_pages(
            repo_path=tmp_path, parsed_files=parsed, source_map=source,
            graph_builder=builder, repo_structure=structure, git_meta_map={},
            regenerate_paths=list(source), cfg={"embedder": "mock", "language": language,
                                                "enable_onboarding": False},
            concurrency=1, degraded=degraded, full_scope=True, render_budget=1,
            prior_page_ids=deterministic.load_prior_page_ids(tmp_path, load_revisions=True),
            stats_out=stats,
        )
        assert not degraded
        assert not committed.intersection(page.page_id for page in pages)
        committed.update(page.page_id for page in pages)
        with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
            rows = db.execute("SELECT id, metadata_json FROM wiki_pages").fetchall()
        for pid, metadata in rows:
            if pid not in committed:
                continue
            for link in json.loads(metadata).get("related_pages", []):
                target = link["target_page_id"]
                related_targets.add(target)
                assert link["title"] == ("Reviewed B" if saved_prose and target == "file_page:b.py"
                                         else expected[target])
        if stats["render_backlog"] == 0:
            break
    assert committed == set(expected)
    assert related_targets
    if saved_prose:
        with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
            row = db.execute("SELECT title, content, provider_name, metadata_json FROM wiki_pages "
                             "WHERE id='file_page:b.py'").fetchone()
        assert row[:3] == ("Reviewed B", "# b.py\n", "model")
        assert "render_revision" not in json.loads(row[3])


def test_revision_planning_reads_metadata_without_page_bodies(tmp_path):
    from sqlalchemy import event

    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_repository_by_path,
        get_session,
    )
    from repowise.core.persistence.crud import load_prior_pages

    from .test_update_reconciles_stale_pages import _seed

    (tmp_path / ".repowise").mkdir()
    run_async(_seed(tmp_path, {"a.py": "fresh"}))

    async def read_revisions():
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        queries = []
        event.listen(engine.sync_engine, "before_cursor_execute",
                     lambda conn, cursor, sql, params, context, many: queries.append(sql))
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await get_repository_by_path(session, str(tmp_path))
                prior = await load_prior_pages(session, repo.id, include_content=False)
            return prior, queries
        finally:
            await engine.dispose()

    prior, queries = run_async(read_revisions())
    assert prior["file_page:a.py"].content == ""
    assert prior["file_page:a.py"].provider_name == "template"
    assert prior["file_page:a.py"].title == "File: a.py"
    page_reads = [sql for sql in queries if "FROM wiki_pages" in sql]
    assert page_reads
    assert all("wiki_pages.content," not in sql and "wiki_pages.digest" not in sql
               for sql in page_reads)


def test_checkpoint_links_use_module_names_and_saved_titles_outside_scope():
    from types import SimpleNamespace

    from repowise.core.generation.page_generator.render_budget import _record_plan
    from repowise.core.generation.selection import ModuleGroup

    groups = [ModuleGroup("src/ingest", "Ingestion", "python", ("a.py",)),
              ModuleGroup("src/store", "Storage", "python", ("b.py",))]
    run = SimpleNamespace(
        gen=SimpleNamespace(_prior_pages={"file_page:c.py": PriorPage(
            source_hash="", model_name="model", content="", provider_name="model",
            title="Reviewed C",
        )}, _language="en"),
        sel_module_groups=groups, parsed_files=[], git_meta_map={}, pagerank={},
        render_stats=None, _file_import_edges=lambda: [("a.py", "b.py"), ("a.py", "c.py")],
    )
    candidates = {"file_page:a.py", "file_page:b.py", "module_page:src/ingest",
                  "module_page:src/store"}
    _record_plan(run, candidates, [(False, "file_page:a.py")], 1)
    assert {link["target_page_id"]: link["title"] for link in
            run.render_related_pages["file_page:a.py"]} == {
                "file_page:b.py": "File: b.py", "file_page:c.py": "Reviewed C",
            }
    assert run.render_related_pages["module_page:src/ingest"][0]["title"] == "Storage"


def test_an_empty_repository_records_an_empty_plan(tmp_path):
    """No source to parse is a finished run, not a failed plan."""
    stats = {}
    pages = deterministic.regenerate_deterministic_pages(
        repo_path=tmp_path, parsed_files=[], source_map={}, graph_builder=None,
        repo_structure=None, git_meta_map={}, regenerate_paths=[], cfg={},
        concurrency=1, degraded=[], full_scope=True, render_budget=1, stats_out=stats,
    )
    assert pages == []
    assert stats["render_stale_ids"] == set()


def test_the_update_command_reports_template_changes_to_the_planner(tmp_path, monkeypatch):
    """A renderer upgrade, a wiki rebuild or a generation change reaches the planner."""
    from types import SimpleNamespace

    captured = {}
    monkeypatch.setattr(
        deterministic, "regenerate_deterministic_pages",
        lambda **kwargs: captured.update(kwargs) or [],
    )
    run = SimpleNamespace(
        repo_path=tmp_path, parsed_files=[], source_map={}, graph_builder=None,
        repo_structure=None, render_git_meta={}, affected=SimpleNamespace(regenerate=[]),
        cfg={}, degraded=[], dead_code_report=None, file_diffs=[],
        renderer_changed=True, wiki_rebuild=False,
        config=SimpleNamespace(generation_changed=False),
    )
    out = command._TemplatePages(docs_mode="deterministic")
    command._render_template_page_set(
        SimpleNamespace(render_budget=1, concurrency=1), run, out, {}, True
    )
    assert captured["template_changed"] is True


def test_a_changed_source_still_refreshes_a_page_without_a_record(tmp_path):
    """No record only says how the page was written; a changed subject still wins."""
    prior = {}
    _remember(prior, _render(tmp_path, prior, budget=100))
    for page in prior.values():
        page.metadata.pop("render_revision", None)
    refreshed = _render(tmp_path, prior, budget=1, changed={"a.py"})
    assert [page.page_id for page in refreshed] == ["file_page:a.py"]


def test_a_missing_render_plan_fails_the_run(tmp_path, monkeypatch):
    """A budget run that produced no plan must not record completion.

    The planner reports the pages it marked stale; without that set the run cannot
    tell what was rendered or left behind, and advancing ``last_docs_commit`` would
    hide the untouched pages from every later run.
    """
    from types import SimpleNamespace

    from repowise.cli.commands.update_cmd.options import UpdateRun
    from repowise.core.pipeline import PhaseTimings

    run = UpdateRun(start=0.0, timings=PhaseTimings())
    run.repo_path = tmp_path
    run.head = "abc123"
    run.config = SimpleNamespace(generation_changed=False)
    run.parsed_files = []
    run.file_diffs = []
    run.git_meta_map = {}
    run.affected = SimpleNamespace(regenerate=[])

    monkeypatch.setattr(deterministic, "hydrate_symbol_complexity", lambda *a, **k: None)
    monkeypatch.setattr(deterministic, "with_stored_git_meta", lambda *a, **k: {})
    monkeypatch.setattr(deterministic, "load_prior_page_ids", lambda *a, **k: {})
    # Planning failed: no pages and no ``render_stale_ids`` in the stats.
    monkeypatch.setattr(command, "_render_template_page_set", lambda *a, **k: [])

    out = command._TemplatePages(docs_mode="deterministic")
    with pytest.raises(RuntimeError, match="planning failed"):
        command._render_template_pages(
            SimpleNamespace(render_budget=1, defer_docs=False), run, out
        )


def test_checkpoint_failure_keeps_old_rows_stale(tmp_path, monkeypatch):
    import sqlite3

    from repowise.core import persistence

    from .test_update_reconciles_stale_pages import _seed

    (tmp_path / ".repowise").mkdir()
    # A fresh template page with no revision record now counts as current, so
    # the page this test needs in the batch is seeded stale.
    run_async(_seed(tmp_path, {"a.py": "stale"}))

    async def fail_write(*args, **kwargs):
        raise OSError("checkpoint disk unavailable")

    monkeypatch.setattr(persistence, "upsert_page_from_generated", fail_write)
    parsed, source, builder, structure = _repository(tmp_path)
    degraded, stats = [], {}
    pages = deterministic.regenerate_deterministic_pages(
        repo_path=tmp_path, parsed_files=parsed, source_map=source,
        graph_builder=builder, repo_structure=structure, git_meta_map={},
        regenerate_paths=list(source), cfg={"embedder": "mock"}, concurrency=1,
        degraded=degraded, full_scope=True, render_budget=1, stats_out=stats,
        prior_page_ids=deterministic.load_prior_page_ids(tmp_path, load_revisions=True),
        only_page_ids={"file_page:a.py"},
    )
    assert pages == []
    assert any("checkpoint disk unavailable" in warning for warning in degraded)
    with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
        row = db.execute("SELECT metadata_json, freshness_status FROM wiki_pages").fetchone()
    assert row[1] == "stale"
    assert '"render_revision"' not in row[0]


def test_a_checkpoint_that_never_opened_leaves_the_whole_plan_pending(tmp_path, monkeypatch):
    from repowise.cli.commands.update_cmd.persistence import PageCheckpointer

    from .test_update_reconciles_stale_pages import _seed

    (tmp_path / ".repowise").mkdir()
    run_async(_seed(tmp_path, {"a.py": "stale"}))

    async def fail_start(self):
        self.failure = "checkpoint disk unavailable"

    monkeypatch.setattr(PageCheckpointer, "start", fail_start)
    parsed, source, builder, structure = _repository(tmp_path)
    degraded, stats = [], {}
    pages = deterministic.regenerate_deterministic_pages(
        repo_path=tmp_path, parsed_files=parsed, source_map=source,
        graph_builder=builder, repo_structure=structure, git_meta_map={},
        regenerate_paths=list(source), cfg={"embedder": "mock"}, concurrency=1,
        degraded=degraded, full_scope=True, render_budget=1, stats_out=stats,
        prior_page_ids=deterministic.load_prior_page_ids(tmp_path, load_revisions=True),
        only_page_ids={"file_page:a.py"},
    )
    assert pages == []
    assert stats["render_stale_ids"] == {"file_page:a.py"}
    assert any("Page checkpoint failed: checkpoint disk unavailable" in d for d in degraded)


def test_checkpoint_survives_cancel_before_the_next_page(tmp_path, monkeypatch):
    import asyncio
    import sqlite3

    from repowise.cli.helpers import get_db_url_for_repo
    from repowise.core.persistence import create_engine, init_db

    (tmp_path / ".repowise").mkdir()

    async def setup():
        engine = create_engine(get_db_url_for_repo(tmp_path))
        await init_db(engine)
        await engine.dispose()

    run_async(setup())
    original = PageGenerator._render_file_page
    calls = 0

    async def interrupted(self, parsed, ctx):
        nonlocal calls
        calls += 1
        if calls == 2:
            # Cancel only after the first transaction landed. Work still in
            # flight when cancellation arrives is allowed to be lost.
            for _ in range(100):
                with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
                    if db.execute("SELECT count(*) FROM wiki_pages").fetchone()[0]:
                        break
                await asyncio.sleep(0.01)
            raise asyncio.CancelledError
        return await original(self, parsed, ctx)

    monkeypatch.setattr(PageGenerator, "_render_file_page", interrupted)
    parsed, source, builder, structure = _repository(tmp_path)
    with pytest.raises(asyncio.CancelledError):
        deterministic.regenerate_deterministic_pages(
            repo_path=tmp_path, parsed_files=parsed, source_map=source,
            graph_builder=builder, repo_structure=structure, git_meta_map={},
            regenerate_paths=[p.file_info.path for p in parsed], cfg={"embedder": "mock"},
            concurrency=1, degraded=[], full_scope=True, render_budget=3,
            only_page_ids={f"file_page:{name}.py" for name in ("a", "b", "c")},
        )
    with sqlite3.connect(tmp_path / ".repowise" / "wiki.db") as db:
        rows = db.execute("SELECT id, metadata_json FROM wiki_pages").fetchall()
    assert 1 <= len(rows) < 3
    assert all('"render_revision"' in metadata for _, metadata in rows)


@pytest.mark.parametrize("renderer_changed", [False, True])
def test_partial_batches_retain_stamp_and_previously_committed_pages(
    tmp_path, monkeypatch, renderer_changed,
):
    from repowise.cli.helpers import load_state, release_update_lock, save_state

    from ._real_call_guard import guard_real_calls
    from .test_update_progress_json import _split_output_runner
    from .test_update_reconciles_stale_pages import _git, _repo_at_head, _seed, _state_at

    repo, head = _repo_at_head(tmp_path)
    run_async(_seed(repo, {"foo.py": "stale"}))
    _state_at(repo, head)
    state = load_state(repo)
    initial_stamp = state["renderer_fingerprint"]
    if renderer_changed:
        state["renderer_fingerprint"] = "old-renderer"
    save_state(repo, state)
    guard_real_calls(monkeypatch, allow_git=True)
    # TEMP DEBUG: record why the budget never drains on CI.
    import json as _json
    from dataclasses import asdict as _asdict

    from repowise.core.generation.page_generator import render_budget as _rb

    _fact_snaps = []
    _orig_facts = _rb._fact_digests

    def _recording_facts(run):
        snap = {}
        for path in run.source_map:
            context = run.file_page_contexts.get(path)
            facts = _asdict(context) if context is not None else {}
            facts.pop("rag_context", None)
            facts.pop("dependency_summaries", None)
            facts["git_metadata"] = (run.git_meta_map or {}).get(path)
            snap[path] = _json.dumps(facts, sort_keys=True, separators=(",", ":"), default=str)
        _fact_snaps.append(snap)
        return _orig_facts(run)

    monkeypatch.setattr(_rb, "_fact_digests", _recording_facts)
    _plan_log = []
    _orig_plan = _rb._record_plan

    def _recording_plan(run, candidates, stale, budget):
        _orig_plan(run, candidates, stale, budget)
        _plan_log.append({
            "candidates": sorted(candidates),
            "stale": [[p, pid] for p, pid in sorted(stale)],
            "selected": sorted(run.only_page_ids),
            "prior": {
                k: [v.freshness_status, v.metadata.get("render_revision")]
                for k, v in run.gen._prior_pages.items() if v is not None
            },
            "revisions": dict(run.render_revisions),
        })

    monkeypatch.setattr(_rb, "_record_plan", _recording_plan)
    _l8_log = []
    from repowise.core.generation import onboarding as _ob
    from repowise.core.generation.onboarding.subkinds import how_it_works as _hiw
    from repowise.core.generation.page_generator import levels as _lv
    from repowise.core.generation.page_generator import pertype as _pt

    def _wrap_build(signals):
        out = _hiw._build(signals)
        _l8_log.append({
            "where": "build", "ctx": out is not None,
            "flows": len(out.flows) if out else None,
            "kg_tour": len(out.kg_tour_steps) if out else None,
            "journeys": len(signals.journeys),
            "kg_tour_sig": len(signals.kg_tour_steps or ()),
        })
        return out

    for _spec in _ob.iter_specs():
        if _spec.slot == "how_it_works":
            object.__setattr__(_spec, "build_context", _wrap_build)
    _orig_page = _pt.PerTypeGenerationMixin._onboarding_page

    async def _wrap_page(self, spec, signals, ctx):
        res = await _orig_page(self, spec, signals, ctx)
        _l8_log.append({"where": "page", "slot": spec.slot, "ctx_none": ctx is None,
                        "page": None if res is None else getattr(res, "page_id", "?")})
        return res

    monkeypatch.setattr(_pt.PerTypeGenerationMixin, "_onboarding_page", _wrap_page)
    _orig_l8 = _lv.build_level8_coros

    async def _wrap_l8(run):
        coros = await _orig_l8(run)
        _l8_log.append({"where": "l8", "n": len(coros),
                        "only": sorted(run.only_page_ids or [])})
        return coros

    monkeypatch.setattr(_lv, "build_level8_coros", _wrap_l8)
    seen = set()
    for _ in range(12):
        try:
            result = _split_output_runner().invoke(command.update_command, [
                str(repo), "--no-workspace", "--index-only", "--render-budget", "1",
                "--progress", "json",
            ])
        finally:
            release_update_lock(repo)
        assert result.exit_code == 0, result.output
        import sqlite3
        with sqlite3.connect(repo / ".repowise" / "wiki.db") as db:
            current = {pid for pid, freshness in db.execute(
                "SELECT id, freshness_status FROM wiki_pages"
            ) if freshness != "tombstone"}
        assert seen <= current
        seen = current
        state = load_state(repo)
        print(f"DEBUG renderer_changed={renderer_changed} iter={_} pending={state.get('pending_render_pages')} rows={sorted(current)}")
        for _item in _l8_log:
            print("DEBUG l8log", _json.dumps(_item, sort_keys=True))
        for _line in result.output.splitlines():
            if any(w in _line.lower() for w in ("degrad", "error", "fail", "traceback")):
                print("DEBUG out", _line[:300])
        _l8_log.clear()
        if not state.get("pending_render_pages"):
            break
        assert state["renderer_fingerprint"] == (
            "old-renderer" if renderer_changed else initial_stamp
        )
    for _i, _plan in enumerate(_plan_log):
        print(f"DEBUG plan iter={_i} selected={_plan['selected']} stale={_plan['stale']}")
        for _pid in _plan["selected"]:
            _prev = _plan["prior"].get(_pid)
            _rev = _plan["revisions"].get(_pid)
            print(f"DEBUG   {_pid}: stored={_prev} now={_rev}")
        if _i > 0 and _i - 1 < len(_fact_snaps):
            _a, _b = _fact_snaps[_i - 1], _fact_snaps[_i]
            for _path in sorted(_b):
                _da = _json.loads(_a.get(_path, "{}"))
                _db = _json.loads(_b[_path])
                _diff = [k for k in _db if _da.get(k) != _db[k]]
                if _diff:
                    print(f"DEBUG   facts[{_path}] changed: {_diff}")
    assert state["pending_render_pages"] == 0
    assert state["renderer_fingerprint"] != "old-renderer"
    assert _git(repo, "rev-parse", "HEAD") == head


def test_killed_renderer_resumes_from_committed_rows(tmp_path):
    import os
    import sqlite3
    import subprocess
    import sys
    import time

    from .test_update_reconciles_stale_pages import _seed

    repo = tmp_path / "repo"
    repo.mkdir()
    _repository(repo)
    (repo / ".repowise").mkdir()
    run_async(_seed(repo, {f"{name}.py": "fresh" for name in ("a", "b", "c")}))
    code = '''
import asyncio, sys
from pathlib import Path
from tests.unit.cli.test_render_budget import _repository
from repowise.cli.commands.update_cmd import deterministic
from repowise.core.generation import PageGenerator
repo = Path(sys.argv[1])
original = PageGenerator._render_file_page
async def slow(self, parsed, ctx):
    await asyncio.sleep(0.2)
    return await original(self, parsed, ctx)
PageGenerator._render_file_page = slow
parsed, source, builder, structure = _repository(repo)
deterministic.regenerate_deterministic_pages(
    repo_path=repo, parsed_files=parsed, source_map=source,
    graph_builder=builder, repo_structure=structure, git_meta_map={},
    regenerate_paths=list(source), cfg={"embedder": "mock"}, concurrency=1,
    degraded=[], full_scope=True, render_budget=3, stats_out={},
    only_page_ids={f"file_page:{name}.py" for name in ("a", "b", "c")},
)
'''
    child = subprocess.Popen([sys.executable, "-c", code, str(repo)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=os.environ.copy())
    db_path = repo / ".repowise" / "wiki.db"
    committed = set()
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and child.poll() is None:
            with sqlite3.connect(db_path) as db:
                rows = db.execute("SELECT id, metadata_json FROM wiki_pages").fetchall()
            committed = {pid for pid, metadata in rows if '"render_revision"' in metadata}
            if committed:
                child.kill()
                break
            time.sleep(0.02)
        assert committed, "child never committed a rendered page"
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=10)
    with sqlite3.connect(db_path) as db:
        rows = db.execute("SELECT id, metadata_json, freshness_status FROM wiki_pages").fetchall()
    committed = {pid for pid, metadata, _ in rows if '"render_revision"' in metadata}
    assert 0 < len(committed) < 3
    assert any(freshness == "stale" for _, _, freshness in rows)
    parsed, source, builder, structure = _repository(repo)
    resumed = deterministic.regenerate_deterministic_pages(
        repo_path=repo, parsed_files=parsed, source_map=source,
        graph_builder=builder, repo_structure=structure, git_meta_map={},
        regenerate_paths=list(source), cfg={"embedder": "mock"}, concurrency=1,
        degraded=[], full_scope=True, render_budget=3, stats_out={},
        prior_page_ids=deterministic.load_prior_page_ids(repo, load_revisions=True),
        only_page_ids={f"file_page:{name}.py" for name in ("a", "b", "c")},
    )
    assert {page.page_id for page in resumed} == set(f"file_page:{name}.py" for name in ("a", "b", "c")) - committed
