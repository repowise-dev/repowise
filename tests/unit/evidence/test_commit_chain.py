"""commit_chain: the indexed commit's first-parent history, and a host checking runs through it."""

from __future__ import annotations

import asyncio
import itertools
import json
import subprocess
from pathlib import Path

import pytest

from repowise.core.evidence import EVIDENCE_FORMAT
from repowise.core.evidence.commit_chain import CommitChain, read_commit_chain
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine
from repowise.core.persistence.models import EvidenceErrorGroup, Repository
from tests.unit.evidence.test_error_convert import _export, indexed  # noqa: F401 (fixture)

A, B, C, D = ("a" * 40, "b" * 40, "c" * 40, "d" * 40)


# --- the record ---------------------------------------------------------------


def test_paths_between_is_the_union_of_the_commits_between() -> None:
    chain = CommitChain((A, B, C), (frozenset({"x.py"}), frozenset({"y.py", "z.py"})))
    assert chain.head == A
    assert chain.paths_between(A, A) == frozenset()
    assert chain.paths_between(A, B) == {"x.py"}
    assert chain.paths_between(A, C) == {"x.py", "y.py", "z.py"}
    assert chain.paths_between(C, B) == {"y.py", "z.py"}
    assert chain.paths_between(A, D) is None and chain.paths_between(D, A) is None


def test_the_record_round_trips_and_refuses_any_other_shape() -> None:
    chain = CommitChain((A, B, C), (frozenset({"x.py"}), frozenset({"x.py", "y.py"})))
    data = json.loads(json.dumps(chain.to_json()))
    assert data["paths"] == ["x.py", "y.py"] and data["changes"] == [[0], [0, 1]]
    assert CommitChain.from_json(data) == chain
    for bad in (
        None,
        {**data, "version": 2},
        {**data, "commits": [A, A, C]},
        {**data, "commits": [A.upper(), B, C]},
        {**data, "changes": [[0]]},
        {**data, "changes": [[0], [5]]},
        {**data, "changes": [[0], [True]]},
        {**data, "paths": "x.py"},
    ):
        with pytest.raises(ValueError):
            CommitChain.from_json(bad)


# --- read from git ------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(root: Path, files: dict[str, str | None], message: str) -> str:
    for path, text in files.items():
        if text is None:
            (root / path).unlink()
        else:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--allow-empty", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def history(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """Main with an empty commit, a rename, a merged branch, a change made and undone."""
    root = tmp_path
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "a@example.com")
    _git(root, "config", "user.name", "A")
    _git(root, "config", "core.autocrlf", "false")
    shas = {"root": _commit(root, {"a.py": "1\n", "b.py": "1\n"}, "root")}
    shas["empty"] = _commit(root, {}, "empty")
    shas["rename"] = _commit(root, {"b.py": None, "c.py": "1\n"}, "rename")
    _git(root, "checkout", "-q", "-b", "topic")
    shas["topic"] = _commit(root, {"d.py": "1\n", "dir/e.py": "1\n"}, "topic")
    _git(root, "checkout", "-q", "main")
    shas["main"] = _commit(root, {"a.py": "2\n"}, "main")
    _git(root, "merge", "-q", "--no-ff", "--no-edit", "topic")
    shas["merge"] = _git(root, "rev-parse", "HEAD")
    shas["undo1"] = _commit(root, {"a.py": "3\n"}, "change")
    shas["head"] = _commit(root, {"a.py": "2\n"}, "change back")
    return root, shas


def test_the_chain_follows_first_parents_with_each_commits_files(history) -> None:
    root, shas = history
    chain = read_commit_chain(root, shas["head"])
    assert chain is not None
    assert chain.commits == tuple(
        shas[k] for k in ("head", "undo1", "merge", "main", "rename", "empty", "root")
    )
    # The merge brings the branch's files against its first parent; a rename is both names.
    assert chain.paths_between(shas["merge"], shas["main"]) == {"d.py", "dir/e.py"}
    assert chain.paths_between(shas["rename"], shas["empty"]) == {"b.py", "c.py"}
    assert chain.paths_between(shas["empty"], shas["root"]) == frozenset()
    # A commit only on the branch is off the chain: unknown, not "unchanged".
    assert chain.paths_between(shas["head"], shas["topic"]) is None


def test_the_chain_never_names_fewer_files_than_git_diff(history) -> None:
    root, shas = history
    chain = read_commit_chain(root, shas["head"])
    assert chain is not None
    for base, other in itertools.combinations(chain.commits, 2):
        diff = set(_git(root, "diff", "--name-only", "--no-renames", base, other).split())
        assert diff <= chain.paths_between(base, other)
    # A change made and undone is named (fail closed), though git diff shows none.
    assert chain.paths_between(shas["head"], shas["merge"]) == {"a.py"}
    assert _git(root, "diff", "--name-only", shas["head"], shas["merge"]) == ""


def test_the_chain_ends_at_its_bounds_and_refuses_what_git_cannot_read(history) -> None:
    root, shas = history
    short = read_commit_chain(root, shas["head"], max_commits=3)
    assert short is not None and short.commits[-1] == shas["merge"]
    assert short.paths_between(shas["head"], shas["main"]) is None
    # The commit whose files overflow the budget ends the chain; its own files are never read.
    tight = read_commit_chain(root, shas["head"], max_paths=2)
    assert tight is not None and tight.commits == (shas["head"], shas["undo1"], shas["merge"])
    assert read_commit_chain(root, "f" * 40) is None
    assert read_commit_chain(root, "HEAD") is None
    assert read_commit_chain(root / "missing", shas["head"]) is None


def test_an_index_of_a_subdirectory_names_files_as_its_index_does(history) -> None:
    root, _ = history
    _commit(root, {"dir/e.py": "2\n", "a.py": "4\n"}, "both")
    head = _commit(root, {}, "head")
    chain = read_commit_chain(root / "dir", head)
    assert chain is not None
    base = chain.commits[2]
    assert chain.paths_between(head, base) == {"e.py"}
    git = _git(root / "dir", "diff", "--name-only", "--relative", base, head)
    assert set(git.split()) <= chain.paths_between(head, base)


def test_a_record_larger_than_the_writer_writes_is_refused() -> None:
    from repowise.core.evidence.commit_chain import MAX_COMMITS

    shas = [f"{i:040x}" for i in range(MAX_COMMITS + 1)]
    data = {"version": 1, "commits": shas, "paths": [], "changes": [[] for _ in shas[1:]]}
    with pytest.raises(ValueError, match="larger"):
        CommitChain.from_json(data)
    with pytest.raises(ValueError):
        CommitChain.from_json({"version": True, "commits": [A], "paths": [], "changes": []})


# --- a host with no checkout -------------------------------------------------------


def _ingest(root: Path, data: bytes, **options) -> tuple[dict, list]:
    from sqlalchemy import select

    from repowise.core.evidence.add import ingest_evidence

    async def run() -> tuple[dict, list]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                payload = await ingest_evidence(
                    session, repo, data, repo_path=root, **{"workload_class": None, **options}
                )
                rows = (await session.execute(select(EvidenceErrorGroup))).scalars().all()
                return payload, [_row(r) for r in rows]
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _row(row: EvidenceErrorGroup) -> dict:
    keep = ("raised_symbol_id", "raised_line", "raised_reason", "handler_symbol_id", "frames_json")
    return {k: getattr(row, k) for k in keep}


def _hosted(root: Path, data: bytes, chain: CommitChain | None) -> tuple[dict, list]:
    """*data* stored the way a host with the index and no clone stores it."""
    return _ingest(
        root,
        data,
        workload="sentry:sentry.io/acme/api",
        checkout_root=root / "no-checkout",
        require_checkout=False,
        runtime_root="/srv/app",
        history=chain,
    )


@pytest.mark.parametrize("at", ["old", "new"])
def test_a_host_with_the_chain_joins_what_the_checkout_joins(indexed, at) -> None:  # noqa: F811
    root, old, new = indexed
    chain = read_commit_chain(root, new)
    sha = {"old": old, "new": new}[at]
    data = _export(sha, root)

    _, hosted = _hosted(root, data, chain)
    _, local = _ingest(
        root,
        data,
        workload="sentry:sentry.io/acme/api",
        checkout_root=root,
        runtime_root="/srv/app",
    )

    assert hosted[-1] == local[-1]
    (row,) = hosted[:1]
    assert row["raised_symbol_id"] == "app/db.py::load"
    if at == "old":
        # app/users.py changed since: neither its frame nor the route's handler joins.
        assert row["handler_symbol_id"] is None
        assert {f["reason"] for f in json.loads(row["frames_json"]) if f["symbol_id"] is None} >= {
            "changed_since_release"
        }
    else:
        assert row["handler_symbol_id"] == "app/users.py::get_user"


def test_a_host_without_the_chain_or_off_it_joins_no_frame(indexed) -> None:  # noqa: F811
    root, old, new = indexed
    _, (row,) = _hosted(root, _export(old, root), None)
    assert row["raised_symbol_id"] is None and row["raised_reason"] == "release_unreadable"
    other = CommitChain((C, B), (frozenset(),))
    _, rows = _hosted(root, _export(new, root), other)
    assert rows[-1]["raised_reason"] == "release_unreadable"
    _, rows = _hosted(root, _export("e" * 40, root), read_commit_chain(root, new))
    assert rows[-1]["raised_reason"] == "release_unreadable"


def test_a_v1_profile_at_an_older_commit_is_checked_through_the_chain(indexed) -> None:  # noqa: F811
    root, old, new = indexed
    doc = {
        "format": EVIDENCE_FORMAT,
        "kind": "profile",
        "commit_sha": old,
        "value_kind": "wall",
        "unit": "samples",
        "total": 20,
        "symbols": [
            {"path": "app/users.py", "function": "get_user", "line": 1, "self": 5, "total": 10},
            {"path": "app/db.py", "function": "load", "line": 1, "self": 5, "total": 5},
        ],
    }
    payload, _ = _ingest(
        root,
        json.dumps(doc).encode(),
        workload="app",
        workload_class="entry_point",
        checkout_root=root / "no-checkout",
        require_checkout=False,
        history=read_commit_chain(root, new),
        allow_partial=True,
    )
    assert payload["commit_checked"] is True
    assert payload["matched"] == 1
    assert payload["skipped"] == {"changed_since_profile": 1}


def test_git_output_of_any_other_shape_reads_as_no_chain() -> None:
    from repowise.core.evidence.commit_chain import _records

    good = b"\0\0" + A.encode() + b"\0\nx.py\0y.py\0\0\0" + B.encode() + b"\0"
    assert _records(good) == [(A, [b"x.py", b"y.py"]), (B, [])]
    for bad in (
        b"\0" + A.encode() + b"\0\nx.py\0",  # one empty field before an id
        b"\0\0" + A.encode() + b"\0x.py\0",  # first name without its newline
        b"\0\0" + A.encode() + b"\0\n\0",  # an empty name
        b"\0\0" + A.encode() + b"\0\nx.py\0\0y.py\0",  # one empty field mid-list
        b"x.py\0",  # a name before any commit
    ):
        assert _records(bad) is None


def test_a_name_no_index_holds_ends_the_chain_or_refuses_the_record() -> None:
    from repowise.core.evidence.commit_chain import _bounded

    chain = _bounded([(A, [b"x.py"]), (B, [b"a\rb.py"]), (C, [])], 100)
    assert chain.commits == (A, B)
    data = CommitChain((A, B), (frozenset({"x.py"}),)).to_json()
    for name in ("", "a\rb.py", "a\0b"):
        with pytest.raises(ValueError):
            CommitChain.from_json({**data, "paths": [name]})


def test_a_converted_profile_read_against_a_checkout_the_host_lacks(indexed) -> None:  # noqa: F811
    """A CI upload names the runner's checkout, which is not on the host."""
    from repowise.core.evidence.add import evidence_caps, prepare_evidence_files, store_evidence

    root, old, new = indexed
    runner = "/home/runner/work/app/app"
    frames = [
        {"name": "get_user", "file": f"{runner}/app/users.py", "line": 1},
        {"name": "load", "file": f"{runner}/app/db.py", "line": 1},
    ]
    data = json.dumps(
        {
            "$schema": "https://www.speedscope.app/file-format-schema.json",
            "exporter": "pyinstrument@5.1.3",
            "shared": {"frames": frames},
            "profiles": [
                {"type": "sampled", "unit": "seconds", "samples": [[0, 1]], "weights": [2.0]}
            ],
        }
    ).encode()
    prepared = prepare_evidence_files(
        [("profile.json", data)], checkout_root=Path(runner), commit=old
    )

    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                stored = await store_evidence(
                    session,
                    repo,
                    prepared,
                    repo_path=root / "no-checkout",
                    workload="app",
                    workload_class="entry_point",
                    caps=evidence_caps(None)[1],
                    allow_partial=True,
                    history=read_commit_chain(root, new),
                )
                return stored.payload
        finally:
            await engine.dispose()

    payload = asyncio.run(run())
    assert payload["commit_checked"] is True
    assert payload["stored"] is True
    assert payload["skipped"].get("changed_since_profile") == 1
