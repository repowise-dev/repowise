"""A file nobody edited is judged by the bar and the users it has now.

Some findings need a file or function to be among the most used of the repository, so a
commit elsewhere can move the bar, or the count, under a file it does not touch. After each
commit here the health rows of the update equal those of a fresh index.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.commands.update_cmd import command, persistence
from repowise.cli.helpers import release_update_lock
from repowise.cli.main import cli
from repowise.core.analysis.health import engine
from repowise.core.cache_seal import dump_sealed_pickle, load_sealed_pickle
from repowise.core.persistence import crud
from repowise.core.pipeline.incremental import graph, persist_index
from repowise.core.pipeline.incremental.graph_seed import _CACHE_NAME

from .update_parity.store_compare import Difference, compare

_INIT = (
    "init", "-y", "--no-prose", "--embedder", "mock", "--no-editor-setup", "--no-hook",
    "--no-agents", "--no-workspace",
)  # fmt: skip
_UPDATE = ("update", "--index-only", "--no-workspace", "--no-agents")
_START = datetime(2026, 1, 5, 9, tzinfo=UTC)
_HEALTH = ("health_findings", "health_file_metrics", "performance_")

_RULES = [f"rule{i}" for i in range(12)]
_IMPORT_RULES = "".join(f"from rules.{rule} import {rule}\n" for rule in _RULES)


def _runs_rules(name: str) -> str:
    return f"def {name}(row):\n" + "".join(f"    {rule}(row)\n" for rule in _RULES)


def _long(name: str) -> str:
    """Long and branched enough for a brain method."""
    args = [f"a{i}" for i in range(12)]
    body = "".join(
        f"    if {arg} > {i}:\n" + "".join(f"        total += {arg} * {n}\n" for n in range(6))
        for i, arg in enumerate(args)
    )
    return f"def {name}({', '.join(args)}):\n    total = 0\n{body}    return total\n"


def _pairs(name: str) -> str:
    return (
        f"def {name}(rows):\n    found = []\n    for a in rows:\n        for b in rows:\n"
        "            if a == b:\n                found.append((a, b))\n    return found\n"
    )


def _uses(module: str, name: str, users: range) -> dict[str, str]:
    """A file per user, which imports and calls *name*."""
    return {
        f"uses/{module}_{i}.py": (
            f"from rules.{module} import {name}\n\n\n"
            f"def use_{module}_{i}(rows):\n    return {name}(rows)\n"
        )
        for i in users
    }


_READS = "def read(path):\n    with open(path) as f:\n        return f.read()\n"

# Every rule has three users, and so do billing.py, pairs.py and files.py: at the bar.
_BASE = {
    "rules/__init__.py": "",
    "uses/__init__.py": "",
    **{f"rules/{rule}.py": f"def {rule}(row):\n    return row\n" for rule in _RULES},
    **{
        f"uses/all{i}.py": f"{_IMPORT_RULES}\n\n{_runs_rules(f'run{i}')}" for i in range(3)
    },
    "rules/billing.py": _long("bill"),
    "rules/pairs.py": _pairs("equal_pairs"),
    "rules/files.py": _READS,
    # Used by many, so it stays above any bar here.
    "rules/pricing.py": _long("price"),
    # One user short of the bar.
    "rules/taxes.py": _long("tax"),
    "rules/doubles.py": _pairs("double_pairs"),
    **_uses("billing", "bill", range(3)),
    **_uses("pairs", "equal_pairs", range(3)),
    **_uses("files", "read", range(3)),
    **_uses("pricing", "price", range(9)),
    **_uses("taxes", "tax", range(2)),
    **_uses("doubles", "double_pairs", range(2)),
    "rules/bootstrap.py": "READY = True\n",
}


def _git(repo: Path, *args: str, day: int = 0) -> None:
    stamp = (_START + timedelta(days=day)).isoformat()
    who = {
        f"GIT_{role}_{key}": value
        for role in ("AUTHOR", "COMMITTER")
        for key, value in (("NAME", "Ada"), ("EMAIL", "ada@example.invalid"), ("DATE", stamp))
    }
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, env={**os.environ, **who}
    )


class _Repo:
    """A repository with an index, and a fresh index of it beside after each commit."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.monkeypatch, self.day = root, monkeypatch, 0
        self.exits = (0,)
        self.path = root / "update" / "repo"
        self.path.mkdir(parents=True)
        _git(self.path, "init", "-q", "-b", "main")
        _git(self.path, "config", "core.autocrlf", "false")
        # Or each commit also changes the config an index writes there.
        (self.path / ".git" / "info" / "exclude").write_text(".repowise/\n", encoding="utf-8")

    def commit(self, files: dict[str, str | None]) -> None:
        self.write(files)
        self.day += 1
        _git(self.path, "add", "-A", day=self.day)
        _git(self.path, "commit", "-q", "-m", f"feat: day {self.day}", day=self.day)

    def run(self, repo: Path, args: tuple[str, ...]) -> Path:
        store = repo / ".repowise"
        store.mkdir(exist_ok=True)
        # Owners are stored under a digest with this key, drawn anew for each store.
        (store / "events.key").write_text("0" * 64, encoding="utf-8")
        self.monkeypatch.setenv(
            "REPOWISE_DB_URL", f"sqlite+aiosqlite:///{(store / 'wiki.db').as_posix()}"
        )
        try:
            result = CliRunner().invoke(cli, [*args, str(repo)], catch_exceptions=False)
            assert result.exit_code in self.exits, result.output
        finally:
            release_update_lock(repo)
        return store

    def init(self) -> Path:
        return self.run(self.path, _INIT)

    def fresh(self, init: tuple[str, ...] = _INIT) -> Path:
        repo = self.root / f"fresh{self.day}" / "repo"
        shutil.copytree(self.path, repo, symlinks=True, ignore=shutil.ignore_patterns(".repowise"))
        return self.run(repo, init)

    def write(self, files: dict[str, str | None]) -> None:
        for rel, text in files.items():
            path = self.path / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8", newline="\n")

    def follow(
        self, files: dict[str, str | None], *flags: str
    ) -> tuple[list[Difference], set[tuple]]:
        """Commit *files* and update. What differs from a fresh index, and its findings."""
        self.commit(files)
        store, fresh = self.run(self.path, (*_UPDATE, *flags)), self.fresh()
        found = compare(store, fresh)[0]
        return [d for d in found if _of_health(d)], _findings(fresh)


def _of_health(difference: Difference) -> bool:
    label = difference.label
    if label.startswith("performance_opportunities") and label.endswith("-row"):
        # Kept as history when its finding goes, as a plan is.
        return "resolved" not in difference.left
    return label.startswith(_HEALTH) and not label.endswith("analyzed_commit")


def _findings(store: Path) -> set[tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        return set(
            db.execute(
                "SELECT biomarker_type, file_path FROM health_findings WHERE status = 'open'"
            )
        )


def _shown(differences: list[Difference]) -> str:
    return "\n".join(f"{d.label} {d.row}\n   {d.left}\n   {d.right}" for d in differences)


_BRAIN, _QUADRATIC, _HOT_IO = "brain_method", "nested_loop_quadratic", "hot_path_sync_io"
_AT_THE_BAR = {
    (_BRAIN, "rules/billing.py"),
    (_QUADRATIC, "rules/pairs.py"),
    (_HOT_IO, "rules/files.py"),
}


@pytest.mark.parametrize("snapshot", [True, False], ids=["snapshot", "no-snapshot"])
def test_a_moved_bar_judges_the_files_nobody_edited(tmp_path, monkeypatch, snapshot) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _findings(repo.init()) >= _AT_THE_BAR

    def follow(files):
        if not snapshot:
            (repo.path / ".repowise" / "graph_seed_edges.pkl").unlink()
        return repo.follow(files)

    different, findings = follow(
        {"rules/bootstrap.py": f"{_IMPORT_RULES}\n\n{_runs_rules('boot')}"}
    )
    assert not _AT_THE_BAR & findings, "the bar must rise past them"
    assert (_BRAIN, "rules/pricing.py") in findings
    assert not different, _shown(different)

    different, findings = follow({"rules/bootstrap.py": "READY = False\n"})
    assert findings >= _AT_THE_BAR, "and fall back"
    assert not different, _shown(different)


def test_a_file_that_gains_or_loses_a_user_is_judged_again(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    assert _findings(repo.init()) >= _AT_THE_BAR
    below = {(_BRAIN, "rules/taxes.py"), (_QUADRATIC, "rules/doubles.py")}

    different, findings = repo.follow(
        {**_uses("taxes", "tax", range(2, 3)), **_uses("doubles", "double_pairs", range(2, 3))}
    )
    assert below <= findings
    assert not different, _shown(different)

    different, findings = repo.follow(
        {
            "uses/taxes_2.py": "N = 1\n",
            "uses/doubles_2.py": "N = 1\n",
            "uses/files_2.py": None,
            # Above the bar before and after: the finding names one user less.
            "uses/pricing_8.py": None,
        }
    )
    assert not findings & (below | {(_HOT_IO, "rules/files.py")})
    assert not different, _shown(different)


_THIRD = {**_uses("taxes", "tax", range(2, 3)), **_uses("doubles", "double_pairs", range(2, 3))}
_CROSSED = {(_BRAIN, "rules/taxes.py"), (_QUADRATIC, "rules/doubles.py")}


@pytest.mark.parametrize("earlier_version", [False, True], ids=["", "earlier-version"])
def test_users_added_before_the_commit_count_as_new_after_it(
    tmp_path, monkeypatch, earlier_version
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    # Stores the graph of the edit, and no health.
    repo.write(_THIRD)
    repo.run(repo.path, ("update", "--working-tree", "--no-workspace", "--no-agents"))
    if earlier_version:  # whose snapshot does not say what its health was written for
        path = repo.path / ".repowise" / _CACHE_NAME
        snapshot = load_sealed_pickle(path, domain=_CACHE_NAME)
        del snapshot["health_usage"]
        dump_sealed_pickle(path, snapshot, domain=_CACHE_NAME)

    different, findings = repo.follow(_THIRD)
    assert findings >= _CROSSED
    assert not different, _shown(different)


def test_a_store_that_could_not_be_read_is_compared_by_the_next_update(
    tmp_path, monkeypatch
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    with monkeypatch.context() as patched:
        patched.setattr(command, "_load_stored_file_signals", lambda _path: None)
        repo.commit(_THIRD)
        repo.run(repo.path, _UPDATE)

    different, findings = repo.follow({"rules/bootstrap.py": "READY = False\n"})
    assert findings >= _CROSSED
    assert not different, _shown(different)


def test_a_file_that_could_not_be_read_is_judged_by_the_next_update(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    walk = engine._walk_request

    def fails(analyzer, pf, vocab):
        if pf.file_info.path in {path for _, path in _CROSSED}:
            raise OSError("in use")
        return walk(analyzer, pf, vocab)

    with monkeypatch.context() as patched:
        patched.setattr(engine, "_walk_request", fails)
        repo.commit(_THIRD)
        assert not _findings(repo.run(repo.path, _UPDATE)) & _CROSSED

    different, findings = repo.follow({"rules/bootstrap.py": "READY = False\n"})
    assert findings >= _CROSSED
    assert not different, _shown(different)


@pytest.mark.parametrize("fails", ["the-pass", "one-file"])
def test_a_changed_file_whose_pass_failed_is_judged_by_the_next_update(
    tmp_path, monkeypatch, fails
) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()

    def broken(*_args, **_kwargs):
        raise OSError("in use")

    edited = "rules/pricing.py"
    walk = engine._walk_request
    with monkeypatch.context() as patched:
        if fails == "the-pass":
            patched.setattr(engine.HealthAnalyzer, "analyze", broken)
        else:
            patched.setattr(
                engine,
                "_walk_request",
                lambda analyzer, pf, vocab: (
                    broken() if pf.file_info.path == edited else walk(analyzer, pf, vocab)
                ),
            )
        repo.commit({edited: "def price(row):\n    return row\n"})
        repo.run(repo.path, _UPDATE)

    different, findings = repo.follow({"rules/bootstrap.py": "READY = False\n"})
    assert (_BRAIN, edited) not in findings
    assert not different, _shown(different)


def _cannot_read(monkeypatch, *paths: str) -> None:
    walk = engine._walk_request

    def request(analyzer, pf, vocab):
        if pf.file_info.path in paths:
            raise OSError("in use")
        return walk(analyzer, pf, vocab)

    monkeypatch.setattr(engine, "_walk_request", request)


@pytest.mark.parametrize(
    ("edited", "also"),
    [
        (("billing",), {}),
        (("billing",), {"rules/bootstrap.py": "READY = False\n"}),
        (("billing", "pricing"), {}),
    ],
    ids=["alone", "with-an-edit", "two-files"],
)
def test_a_revert_after_a_failed_read_brings_the_findings_back(
    tmp_path, monkeypatch, edited, also
) -> None:
    """The range the next update covers again no longer names the file."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    files = [f"rules/{name}.py" for name in edited]
    with monkeypatch.context() as patched:
        _cannot_read(patched, "rules/billing.py")
        repo.commit({path: _BASE[path] + "\nDONE = True\n" for path in files})
        repo.run(repo.path, _UPDATE)

    different, findings = repo.follow({**{path: _BASE[path] for path in files}, **also})
    assert findings >= _AT_THE_BAR
    assert not different, _shown(different)


@pytest.mark.parametrize("gone", [False, True], ids=["edited", "deleted"])
def test_a_revert_after_a_failed_queue_brings_the_findings_back(
    tmp_path, monkeypatch, gone
) -> None:
    """The failed run stored its health rows beside the old queue: the next one settles both."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    path = "rules/billing.py"

    async def fails(*_args, **_kwargs):
        raise RuntimeError("no queue")

    with monkeypatch.context() as patched:
        patched.setattr(crud, "finalize_refactoring_opportunities", fails)
        repo.commit({path: None if gone else "def bill(row):\n    return row\n"})
        repo.run(repo.path, _UPDATE)

    repo.commit({path: _BASE[path]})
    store, fresh = repo.run(repo.path, _UPDATE), repo.fresh()
    different = [d for d in compare(store, fresh)[0] if _of_health(d)]
    assert _findings(store) >= _AT_THE_BAR
    assert not different, _shown(different)
    assert _queue(store) == _queue(fresh)


def _queue(store: Path) -> list[tuple]:
    with closing(sqlite3.connect(store / "wiki.db")) as db:
        rows = db.execute(
            "SELECT opportunity_id, queue_position, rank_score FROM refactoring_opportunities"
            " WHERE status = 'open'"
        )
        found = sorted(rows)
    assert found
    return found


def _does_not_parse(monkeypatch, path: str) -> None:
    add = graph._add_parsed_files

    def without(builder, files, parsed, *args):
        kept = {i: p for i, p in parsed.items() if files[i][0].path != path}
        return add(builder, files, kept, *args)

    monkeypatch.setattr(graph, "_add_parsed_files", without)


def test_a_file_that_did_not_parse_is_judged_by_the_next_update(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    path = "rules/billing.py"
    with monkeypatch.context() as patched:
        _does_not_parse(patched, path)
        repo.commit({path: "def bill(row):\n    return row\n"})
        repo.run(repo.path, _UPDATE)

    different, findings = repo.follow({"rules/bootstrap.py": "READY = False\n"})
    assert (_BRAIN, path) not in findings
    assert not different, _shown(different)


def _re_scores(monkeypatch) -> list[int]:
    scored: list[int] = []
    rescore = persistence._rescore_health_from_db

    async def counted(*args, **kwargs):
        scored.append(1)
        await rescore(*args, **kwargs)

    monkeypatch.setattr(persistence, "_rescore_health_from_db", counted)
    return scored


@pytest.mark.parametrize("fails", [_cannot_read, _does_not_parse], ids=["read", "parse"])
def test_a_file_that_never_reads_costs_one_re_score(tmp_path, monkeypatch, fails) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    scored = _re_scores(monkeypatch)
    fails(monkeypatch, "rules/billing.py")
    counts = []
    for n, path in enumerate(["billing", "bootstrap", "bootstrap"]):
        repo.commit({f"rules/{path}.py": _BASE[f"rules/{path}.py"] + f"\nDONE = {n}\n"})
        repo.run(repo.path, _UPDATE)
        counts.append(len(scored))
    assert counts == [0, 1, 1]


def test_a_re_score_makes_up_for_a_failed_health_write(tmp_path, monkeypatch) -> None:
    """Of the same run, so the next one owes nothing."""
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(_BASE)
    repo.init()
    state = repo.path / ".repowise" / "state.json"
    state.write_text(
        json.dumps({**json.loads(state.read_text("utf-8")), "health_analyzer_version": 1}), "utf-8"
    )
    scored = _re_scores(monkeypatch)

    async def fails(*_args, **_kwargs):
        raise OSError("locked")

    with monkeypatch.context() as patched:
        patched.setattr(persist_index, "persist_partial_health", fails)
        repo.commit({"rules/bootstrap.py": "READY = False\n"})
        repo.run(repo.path, _UPDATE)
    assert scored == [1]
    different, _ = repo.follow({"rules/bootstrap.py": "READY = None\n"})
    assert scored == [1]
    assert not different, _shown(different)


def _table(rows: int, n: int) -> str:
    return "T = {\n" + "".join(f"    'k{i}': {i + n},\n" for i in range(rows)) + "}\n"


_BUSY = "rules/busy.py"
_UNTESTED = ("untested_hotspot", _BUSY)


def _with_a_busy_file(repo: _Repo, users: int) -> None:
    repo.commit({**_BASE, **_uses("busy", "busy", range(users))})
    for n in range(6):
        repo.commit({_BUSY: _table(20, n) + "\n\ndef busy(rows):\n    return T.get(rows)\n"})


def test_an_untested_hotspot_follows_its_users(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    _with_a_busy_file(repo, users=3)
    assert _UNTESTED not in _findings(repo.init())

    # The fourth user opens the gate, the fifth is one more in the finding.
    for user in (3, 4):
        different, findings = repo.follow(_uses("busy", "busy", range(user, user + 1)))
        assert _UNTESTED in findings
        assert not different, _shown(different)

    different, findings = repo.follow({"uses/busy_4.py": None, "uses/busy_3.py": None})
    assert _UNTESTED not in findings
    assert not different, _shown(different)


@pytest.mark.parametrize("flags", [(), ("--refresh-git", "--defer-docs")], ids=["", "refresh-git"])
def test_an_untested_hotspot_follows_its_rank(tmp_path, monkeypatch, flags) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    _with_a_busy_file(repo, users=4)
    assert _UNTESTED in _findings(repo.init())

    busier = [f"rules/rates{i}.py" for i in range(30)]
    different, findings = repo.follow({path: _table(600, 0) for path in busier}, *flags)
    assert _UNTESTED not in findings
    assert not different, _shown(different)

    different, findings = repo.follow(dict.fromkeys(busier), *flags)
    assert _UNTESTED in findings
    assert not different, _shown(different)


# Long enough for the clone scan to report the pair.
_CLONE = """\
def summarize_{name}(records, currency, minimum):
    grouped = {{}}
    skipped = 0
    for record in records:
        amount = record["amount"] * record["quantity"]
        if amount < minimum:
            skipped += 1
            continue
        bucket = grouped.setdefault(record["region"], {{"total": 0, "lines": 0}})
        bucket["total"] += amount
        bucket["lines"] += 1
    ordered = sorted(grouped.items(), key=lambda pair: pair[1]["total"], reverse=True)
    header = f"{{currency}} regions={{len(ordered)}} skipped={{skipped}}"
    body = [f"{{region}}: {{data['total']}} in {{data['lines']}}" for region, data in ordered]
    return "\\n".join([header, *body])
"""


def test_a_commit_that_only_deletes_judges_the_files_that_stay(tmp_path, monkeypatch) -> None:
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            **_BASE,
            "rules/copy_a.py": _CLONE.format(name="a"),
            "rules/copy_b.py": _CLONE.format(name="b"),
            "tests/test_taxes.py": (
                "from rules.taxes import tax\n\n\ndef test_tax():\n    assert tax(*range(12))\n"
            ),
        }
    )
    clone, untested = ("dry_violation", "rules/copy_a.py"), ("untested_complexity", "rules/taxes.py")
    findings = _findings(repo.init())
    assert _AT_THE_BAR | {clone} <= findings
    assert untested not in findings

    different, findings = repo.follow(
        dict.fromkeys(["rules/copy_b.py", "tests/test_taxes.py", "uses/billing_2.py"])
    )
    assert untested in findings
    assert not findings & {clone, (_BRAIN, "rules/billing.py")}
    assert not different, _shown(different)


def test_a_deleted_file_health_does_not_score_moves_the_uses_it_resolved(
    tmp_path, monkeypatch
) -> None:
    args = [f"a{i}" for i in range(12)]
    body = "".join(f"\tif {a} > 1 {{\n" + f"\t\ttotal += {a}\n" * 6 + "\t}\n" for a in args)
    repo = _Repo(tmp_path, monkeypatch)
    repo.commit(
        {
            "go.mod": "module acme.io/shop\n\ngo 1.22\n",
            "lib/bill.go": (
                "package lib\n\ntype Rate struct{ V int }\n\n"
                f"func Bill({', '.join(args)} int) int {{\n\ttotal := 0\n{body}\treturn total\n}}\n"
            ),
            **{
                f"app{i}/use.go": (
                    f'package app{i}\n\nimport "acme.io/shop/lib"\n\nvar T = lib.Rate{{V: {i}}}\n'
                )
                for i in range(4)
            },
        }
    )
    bill = (_BRAIN, "lib/bill.go")
    assert bill in _findings(repo.init())

    different, findings = repo.follow({"go.mod": None})
    assert bill not in findings
    assert not different, _shown(different)
