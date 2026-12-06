"""``step_findings`` adds, for a template row whose line counts each loop item's
rows, that fact, read at the run's commit."""

from __future__ import annotations

import json
from types import SimpleNamespace

from repowise.core.persistence.crud import step_findings
from repowise.core.persistence.models import EvidenceRun
from tests.unit.persistence.helpers import insert_repo

LAYOUT = """<ul>
{% for shelf in shelves %}
  <li>{{ shelf.name }} ({{ shelf.books.all()|length }})</li>
{% endfor %}
</ul>
"""
LINE = "app/templates/layout.html::<template>:3"
#: Jinja's call frame leads the line and ends in the database.
QUERY = json.dumps(
    [
        {
            "name": "Context.call",
            "kind": "library",
            "share": 0.9,
            "leaf": {"name": "DefaultDialect.do_execute", "kind": "library", "share": 0.5},
        }
    ]
)


def _git_commit(root, text: str) -> str:
    import git as gitpython

    repo = gitpython.Repo.init(root)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
    (root / "app" / "templates").mkdir(parents=True, exist_ok=True)
    (root / "app" / "templates" / "layout.html").write_text(text, encoding="utf-8")
    repo.index.add(["app/templates/layout.html"])
    sha = repo.index.commit("layout").hexsha
    repo.close()
    return sha


async def _counts(
    async_session, root, commit: str | None, run: str = "run1", inside: str | None = QUERY
) -> list:
    repo = await insert_repo(async_session, local_path=str(root))
    async_session.add(
        EvidenceRun(
            id=run, repository_id=repo.id, run_key=run, kind="profile",
            format="repowise-evidence-v1", source="cli", workload_name="api",
            workload_class="load_test", commit_sha=commit,
        )
    )  # fmt: skip
    await async_session.flush()
    rows = [SimpleNamespace(symbol_id=LINE, drivers_json=None, inside_json=inside, run_id=run)]
    return [
        f
        for f in await step_findings(async_session, repo.id, rows)
        if f.get("kind") == "template_count"
    ]


async def test_the_line_is_read_at_its_runs_commit(async_session, tmp_path) -> None:
    measured = _git_commit(tmp_path, LAYOUT)
    # Edited since the run: on disk line 3 no longer counts anything.
    (tmp_path / "app" / "templates" / "layout.html").write_text(
        "<!-- header -->\n" + LAYOUT, encoding="utf-8"
    )
    facts = await _counts(async_session, tmp_path, measured)
    assert [(f["symbol"], f["receiver"], f["attr"], f["loads_rows"]) for f in facts] == [
        (LINE, "shelf", "books", True)
    ]


async def test_no_fact_without_a_commit_git_can_read(async_session, tmp_path) -> None:
    _git_commit(tmp_path, LAYOUT)
    assert await _counts(async_session, tmp_path, None) == []
    assert await _counts(async_session, tmp_path, "d" * 40, run="run2") == []


async def test_a_line_whose_run_measured_no_query_under_a_call_is_not_read(
    async_session, tmp_path
) -> None:
    measured = _git_commit(tmp_path, LAYOUT)
    getattr_only = QUERY.replace("Context.call", "Environment.getattr")
    assert await _counts(async_session, tmp_path, measured, inside=getattr_only) == []
