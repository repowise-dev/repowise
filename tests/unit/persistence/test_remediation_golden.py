"""The whole remediation document, and its Markdown, over the seeded shop index.

``golden/remediation.json`` holds the first document and the ``delta`` block of
a re-run after one function was fixed and one file deleted.
``golden/remediation.md`` is the re-run rendered as Markdown. Set
``REPOWISE_REGEN_GOLDEN=1`` to rewrite both after an intended change.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from repowise.core.analysis.health.queue.order import DUE_TIERS
from repowise.core.report.remediation.build import build_remediation
from repowise.core.report.remediation.model import validate
from repowise.core.report.remediation.render import render_markdown
from tests.unit.persistence.test_remediation_units import _ADVISORIES, _ORIGINS, _QUEUE, _seed

_GOLDEN = Path(__file__).parent / "golden"
_REPO = Path(__file__).parents[3]
_NOW = datetime(2026, 12, 16, tzinfo=UTC)
_CATALOG = """\
apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: payments
  annotations:
    repowise.dev/paths: src/**
    repowise.dev/criticality: high
spec: {type: service, lifecycle: production, owner: group:payments}
"""
_DELETED = "src/legacy/Old.java"
_FIXED = "fix1_run"


async def _with_session(root: Path, work) -> None:
    from repowise.core.persistence import (
        create_engine,
        create_session_factory,
        get_session,
        init_db,
    )

    engine = create_engine(f"sqlite+aiosqlite:///{(root / '.repowise' / 'wiki.db').as_posix()}")
    try:
        await init_db(engine)
        async with get_session(create_session_factory(engine)) as session:
            await work(session)
    finally:
        await engine.dispose()


async def _seed_shop(root: Path) -> None:
    """The units seed in a checkout of its own, with a parsed graph and three commits."""
    from repowise.core.persistence.models import GitCommit, GitCommitFile, GraphNode, Repository

    for path in _ORIGINS:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("x = 1\n", encoding="utf-8")
    (root / ".repowise").mkdir()
    (root / ".repowise" / "components.yaml").write_text(_CATALOG, encoding="utf-8")

    async def rows(session) -> None:
        rid = await _seed(session)
        (await session.get(Repository, rid)).local_path = str(root)
        session.add_all(
            GraphNode(
                repository_id=rid,
                node_id=path,
                node_type="file",
                language="java" if path.endswith(".java") else "python",
                symbol_count=2,
                is_test=origin == "test",
            )
            for path, origin in _ORIGINS.items()
        )
        for i, path in enumerate(("src/core.py", "src/core.py", "src/settings.py")):
            sha = f"{i:040d}"
            session.add(
                GitCommit(
                    repository_id=rid,
                    sha=sha,
                    author_name="alice",
                    author_email="alice@example.com",
                    committed_at=_NOW - timedelta(days=i),
                )
            )
            session.add(GitCommitFile(repository_id=rid, sha=sha, file_path=path))

    await _with_session(root, rows)


async def _remediate(root: Path) -> None:
    """One function simplified and one file deleted, as a re-index stores them."""
    from sqlalchemy import delete, update

    from repowise.core.persistence.models import (
        DeadCodeFinding,
        GraphNode,
        HealthFileMetric,
        HealthFinding,
        RefactoringOpportunity,
    )

    (root / _DELETED).unlink()

    async def rows(session) -> None:
        for model in (DeadCodeFinding, HealthFileMetric, RefactoringOpportunity):
            await session.execute(delete(model).where(model.file_path == _DELETED))
        await session.execute(delete(GraphNode).where(GraphNode.node_id == _DELETED))
        await session.execute(delete(HealthFinding).where(HealthFinding.public_id == "hf_run"))
        # The simplified function's remaining finding measures it at its new CCN.
        await session.execute(
            update(HealthFinding)
            .where(HealthFinding.public_id == "hf_crap")
            .values(details_json=json.dumps({"ccn": 12, "crap": 40, "coverage_basis": "measured"}))
        )
        simpler = {"max_ccn": 12, "score": 5.0}
        await session.execute(
            update(HealthFileMetric)
            .where(HealthFileMetric.file_path == "src/core.py")
            .values(**simpler)
        )

    await _with_session(root, rows)


def _queue(*, remediated: bool) -> SimpleNamespace:
    items = [
        i
        for i in _QUEUE.items
        if not remediated or (i.id != _FIXED and i.target.file_path != _DELETED)
    ]
    assert any(i.tier in DUE_TIERS for i in items)
    return SimpleNamespace(items=tuple(items))


async def _build(root: Path, *, remediated: bool = False, baseline: dict | None = None) -> dict:
    """The document; the Fix-first queue and the advisory tiers are stubbed at their readers."""

    async def queue(*_a, **_k):
        return _queue(remediated=remediated)

    async def tiers(*_a, **_k):
        return [
            SimpleNamespace(
                **vars(a), shown_sites=[SimpleNamespace(path=s.split(":")[0]) for s in a.sites()]
            )
            for a in _ADVISORIES
        ]

    with (
        mock.patch("repowise.core.persistence.crud.analysis.fix_first.load_fix_first", queue),
        mock.patch("repowise.core.inventory.advisory_tiers.tier_advisories", tiers),
    ):
        document = await build_remediation(
            [("shop", root)],
            {"kind": "repo", "name": "shop"},
            client="Example client",
            baseline=baseline,
            generated_at=_NOW + timedelta(days=56 if remediated else 0),
        )
    return document


def _normalised(document: dict) -> dict:
    """*document* without what a release or an edit of the precision table's comments moves."""
    document = json.loads(json.dumps(document))
    generators = [document["generator"]]
    if document["delta"]:
        generators.append(document["delta"]["baseline"]["generator"])
    for generator in generators:
        generator.update(version="<version>", stamp="<stamp>")
    document["finding_precision"]["sha256"] = "<sha256>"
    return document


async def scenarios(root: Path) -> dict[str, dict]:
    """``{"first": document, "rerun": document}`` of a fresh shop checkout under *root*."""
    await _seed_shop(root)
    first = await _build(root)
    await _remediate(root)
    rerun = await _build(root, remediated=True, baseline=first)
    return {"first": _normalised(first), "rerun": _normalised(rerun)}


def _main(root: str) -> None:
    """What the hash-seed test runs in a process of its own."""
    print(json.dumps(asyncio.run(scenarios(Path(root).resolve()))))


def _check_facts(first: dict, rerun: dict) -> None:
    """What the golden must hold whoever regenerates it: each unit's fate in the re-run."""
    assert validate(first) == [] and validate(rerun) == []
    delta = rerun["delta"]
    assert delta["comparable"] is True and delta["counts"]["new"] == 0
    states = {u["id"]: u["state"] for u in delta["units"]}
    assert set(states) == {u["id"] for u in first["units"]}
    for unit in first["units"]:
        expected = "open"
        if {loc["path"] for loc in unit["locations"]} == {_DELETED}:
            expected = "resolved_removed"
        elif unit["facts"]["extra"].get("fix_first_id") == _FIXED:
            expected = "resolved_verified"
        assert states[unit["id"]] == expected, unit["title"]


async def test_document_and_markdown_match_the_golden(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("REPOWISE_DB_URL", raising=False)
    got = await scenarios((tmp_path / "shop").resolve())
    _check_facts(got["first"], got["rerun"])
    stored = {"first": got["first"], "rerun_delta": got["rerun"]["delta"]}
    text = render_markdown(got["rerun"])
    if os.environ.get("REPOWISE_REGEN_GOLDEN"):
        dumped = json.dumps(stored, indent=2, sort_keys=True) + "\n"
        (_GOLDEN / "remediation.json").write_text(dumped, encoding="utf-8", newline="\n")
        (_GOLDEN / "remediation.md").write_text(text, encoding="utf-8", newline="\n")
    assert stored == json.loads((_GOLDEN / "remediation.json").read_text(encoding="utf-8"))
    assert text == (_GOLDEN / "remediation.md").read_text(encoding="utf-8")


def test_the_document_does_not_depend_on_the_hash_seed(tmp_path) -> None:
    env = {k: v for k, v in os.environ.items() if k != "REPOWISE_DB_URL"}
    code = (
        "import sys; from tests.unit.persistence.test_remediation_golden import _main; "
        "_main(sys.argv[1])"
    )

    def run(seed: str) -> str:
        out = subprocess.run(
            [sys.executable, "-c", code, str(tmp_path / seed / "shop")],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=_REPO,
            env={**env, "PYTHONHASHSEED": seed, "PYTHONIOENCODING": "utf-8"},
        )
        assert out.returncode == 0, out.stderr[-2000:]
        return out.stdout.strip().splitlines()[-1]

    # As text: the order of keys and lists is part of the output.
    assert run("0") == run("4242")
