"""A host with the index and no clone places frames on its own reader of the indexed code.

``read_lines`` on ``store_evidence``, ``ingest_evidence`` and ``ingest_batch``:
the paths it is asked for are put under the repository root first, and a file
that differs from the code that ran is never asked for.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import select

from repowise.core.evidence.add import (
    _indexed_reader,
    _repo_relative,
    evidence_caps,
    prepare_evidence_files,
    store_evidence,
)
from repowise.core.evidence.commit_chain import read_commit_chain
from repowise.core.frame_resolver import checkout_reader
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine
from repowise.core.persistence.models import (
    EvidenceErrorGroup,
    EvidenceSymbolCost,
    Repository,
)
from tests.unit.evidence.test_error_convert import indexed  # noqa: F401 (fixture)
from tests.unit.evidence.test_error_native import (  # noqa: F401 (fixture)
    JOINED,
    RUNTIME_ROOT,
    _at,
    _events,
    _joined,
    _tag,
    checkout,
)

RUNNER = "/home/runner/work/native-app/native-app"


# --- the guard ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "rel",
    [
        "",
        ".",
        "..",
        "../secret.cpp",
        "src/../../secret.cpp",
        "/etc/passwd",
        "//server/share/a.cpp",
        "\\\\server\\share\\a.cpp",
        "C:/Windows/win.ini",
        "c:secret.cpp",
        "src\\..\\..\\secret.cpp",
        "src/a\0.cpp",
    ],
)
def test_a_path_outside_the_root_is_refused_before_the_reader_is_asked(rel: str) -> None:
    asked: list[str] = []
    read = _indexed_reader(lambda p: asked.append(p) or ["x"], frozenset())
    assert _repo_relative(rel) is None
    assert read(rel) is None
    assert asked == []


def test_a_path_under_the_root_is_asked_for_once_in_its_normal_form() -> None:
    asked: list[str] = []
    read = _indexed_reader(lambda p: asked.append(p) or ["x"], frozenset())
    assert read("src/./items.cpp") == ["x"]
    assert read("src\\items.cpp") == ["x"]
    assert read("lib/../src/items.cpp") == ["x"]
    assert asked == ["src/items.cpp"]


def test_a_changed_file_and_an_unknown_change_set_are_never_asked_for() -> None:
    asked: list[str] = []
    changed = _indexed_reader(lambda p: asked.append(p) or ["x"], frozenset({"src/items.cpp"}))
    assert changed("src/items.cpp") is None and changed("src/./items.cpp") is None
    assert changed("src/main.cpp") == ["x"]
    unknown = _indexed_reader(lambda p: asked.append(p) or ["x"], None)
    assert unknown("src/main.cpp") is None
    assert asked == ["src/main.cpp"]


# --- error events ------------------------------------------------------------------


def _rows(root: Path, data: bytes, **options) -> list[dict]:
    from repowise.core.evidence.add import ingest_evidence

    async def run() -> list[dict]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                await ingest_evidence(
                    session,
                    repo,
                    data,
                    repo_path=root,
                    workload="sentry:sentry.io/acme/native",
                    workload_class=None,
                    runtime_root=RUNTIME_ROOT,
                    **options,
                )
                rows = (await session.execute(select(EvidenceErrorGroup))).scalars().all()
                keep = ("raised_symbol_id", "raised_line", "raised_reason", "frames_json")
                return [{k: getattr(r, k) for k in keep} for r in rows]
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _hosted(root: Path, data: bytes, read_lines) -> list[dict]:
    return _rows(
        root,
        data,
        checkout_root=root / "no-checkout",
        require_checkout=False,
        history=read_commit_chain(root, _head(root)),
        read_lines=read_lines,
    )


def _head(root: Path) -> str:
    import git as gitpython

    repo = gitpython.Repo(root)
    try:
        return repo.head.commit.hexsha
    finally:
        repo.close()


@pytest.mark.parametrize("fault", sorted(JOINED))
def test_a_host_reader_places_native_crash_frames_as_the_checkout_does(checkout, fault) -> None:  # noqa: F811
    root, commit = checkout
    event = next(e for e in _events() if _tag(e, "fault") == fault)
    data = json.dumps(_at(event, commit)).encode()
    local = _rows(root, data, checkout_root=root)
    hosted = _hosted(root, data, checkout_reader(root))
    # Each add is its own run (the stores differ in checkout): compare the last group.
    assert hosted[-1] == local[-1]
    assert _joined_ids(hosted[-1]) == JOINED[fault]


def test_the_same_reader_through_the_default_path_changes_nothing(checkout) -> None:  # noqa: F811
    root, commit = checkout
    event = next(e for e in _events() if _tag(e, "fault") == "F9")
    data = json.dumps(_at(event, commit)).encode()
    local = _rows(root, data, checkout_root=root)
    injected = _rows(root, data, checkout_root=root, read_lines=checkout_reader(root))
    assert injected[-1] == local[-1]


def _joined_ids(row: dict) -> list[str]:
    return [f["symbol_id"] for f in json.loads(row["frames_json"]) if f["symbol_id"]]


def _convert_hosted(root: Path, index: str, group, read_lines) -> dict:
    """*group* converted the way a host with the chain and no clone converts it."""
    from repowise.core.evidence.add import _error_commit_code
    from repowise.core.evidence.error_convert import convert_errors
    from repowise.core.evidence.profile_formats.error_run import ErrorRun
    from tests.unit.evidence.test_error_convert import WINDOW

    chain = read_commit_chain(root, index)

    def code_for(commit: str):
        return _error_commit_code(
            None, index, frozenset(), commit, history=chain, read_lines=read_lines
        )

    async def run() -> dict:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                out = await convert_errors(
                    session,
                    "r1",
                    ErrorRun("sentry-issues", (group,), WINDOW),
                    runtime_root=str(root),
                    checkout_root=None,
                    code_for=code_for,
                )
                return out.document
        finally:
            await engine.dispose()

    return asyncio.run(run())


def test_a_host_reader_joins_a_javascript_frame_as_the_checkout_does(indexed) -> None:  # noqa: F811
    """A JavaScript frame joins by the line that ran and its name: it needs the source."""
    from tests.unit.evidence.test_error_convert import (
        _add_symbol,
        _convert,
        _frame,
        _frames,
        _group,
    )

    root, _, new = indexed
    (root / "app" / "users.js").write_text("function getUser() {\n  return x.y\n}\n")
    _add_symbol(root, "app/users.js", "getUser", 1, 3)
    group = _group(
        (
            _frame("getUser", "app/users.js", 2, root=root, platform="node"),
            _frame("listUsers", "app/users.js", 2, root=root, platform="node"),
        ),
        new,
    )
    local = _frames(_convert(root, new, group))
    assert local[0]["function"] == "getUser"
    assert _frames(_convert_hosted(root, new, group, checkout_reader(root))) == local
    assert _frames(_convert_hosted(root, new, group, None)) != local


def test_a_host_reader_is_never_asked_for_a_file_changed_since_the_release(indexed) -> None:  # noqa: F811
    import git as gitpython

    from tests.unit.evidence.test_error_convert import _add_symbol, _frame, _frames, _group

    root, _, _ = indexed
    repo = gitpython.Repo(root)
    files = {"app/users.js": "function getUser() {\n  return x.y\n}\n"}
    files["app/list.js"] = "function listUsers() {\n  return x.z\n}\n"
    for rel, text in files.items():
        (root / rel).write_text(text)
    repo.index.add(sorted(files))
    released = repo.index.commit("js").hexsha
    (root / "app" / "users.js").write_text("// moved\n" + files["app/users.js"])
    repo.index.add(["app/users.js"])
    index = repo.index.commit("later").hexsha
    repo.close()
    _add_symbol(root, "app/users.js", "getUser", 2, 4)
    _add_symbol(root, "app/list.js", "listUsers", 1, 3)
    asked: list[str] = []
    disk = checkout_reader(root)

    def read(rel: str):
        asked.append(rel)
        return disk(rel)

    group = _group(
        (
            _frame("getUser", "app/users.js", 2, root=root, platform="node"),
            _frame("listUsers", "app/list.js", 2, root=root, platform="node"),
        ),
        released,
    )
    changed, unchanged = _frames(_convert_hosted(root, index, group, read))
    assert "app/users.js" not in asked and "app/list.js" in asked
    assert changed["reason"] == "changed_since_release"
    assert unchanged["function"] == "listUsers"


# --- a profile ---------------------------------------------------------------------


# Two indexed classes' methods make ``eng`` the repo's namespace (``place_cpp_frames``).
COLLAPSED = (
    b"main;eng::Tree::FindPairs 3\n"
    b"main;eng::Grid::FindPairs 1\n"
    b"main;eng::Tree::FindPairs;eng::Tree::FindPairs::{lambda(int)#1}::operator() 2\n"
)


@pytest.fixture
def cpp_checkout(tmp_path: Path) -> Path:
    """test_cpp_collapsed's sources committed and indexed."""
    import git as gitpython

    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import HealthFileMetric, WikiSymbol
    from tests.unit.evidence.test_cpp_collapsed import SOURCES, _symbols

    for rel, src in SOURCES.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(src)
    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
        cw.set_value("core", "autocrlf", "false")
    repo.index.add(sorted(SOURCES))
    commit = repo.index.commit("engine").hexsha
    repo.close()

    async def build() -> None:
        (tmp_path / ".repowise").mkdir()
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(
                    Repository(
                        id="r1", name="t", local_path=str(tmp_path), url="", head_commit=commit
                    )
                )
                await session.flush()
                for rel, symbols in _symbols().items():
                    session.add(HealthFileMetric(repository_id="r1", file_path=rel))
                    # The index keeps one row per id (other.cpp declares sTwice in two namespaces).
                    for sym in {s.symbol_id: s for s in reversed(symbols)}.values():
                        session.add(
                            WikiSymbol(
                                repository_id="r1",
                                file_path=rel,
                                symbol_id=sym.symbol_id,
                                name=sym.name,
                                qualified_name=sym.qualified_name,
                                kind=sym.kind,
                                start_line=sym.start_line,
                                end_line=sym.end_line,
                                language="cpp",
                            )
                        )
        finally:
            await engine.dispose()

    asyncio.run(build())
    return tmp_path


def _profile(
    root: Path, checkout_root: Path, repo_path: Path, dirty: bool | None = None, **options
) -> tuple[dict, list]:
    prepared = prepare_evidence_files(
        [("stacks.txt", COLLAPSED)],
        checkout_root=checkout_root,
        commit=_head(root),
        dirty=dirty,
        input_format_name="collapsed",
        value_kind="cpu",
    )

    async def run() -> tuple[dict, list]:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                stored = await store_evidence(
                    session,
                    repo,
                    prepared,
                    repo_path=repo_path,
                    workload="app",
                    workload_class="entry_point",
                    caps=evidence_caps(None)[1],
                    allow_partial=True,
                    **options,
                )
                rows = (
                    (
                        await session.execute(
                            select(EvidenceSymbolCost).where(
                                EvidenceSymbolCost.run_id == stored.payload.get("run_id")
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                return stored.payload, sorted(
                    (r.symbol_id, r.line, r.self_value, r.total_value) for r in rows
                )
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _hosted_profile(root: Path, **options) -> tuple[dict, list]:
    chain = read_commit_chain(root, _head(root))
    return _profile(root, Path(RUNNER), root / "no-checkout", history=chain, **options)


def test_a_host_reader_places_a_collapsed_cpp_stack_as_the_checkout_does(cpp_checkout) -> None:
    root = cpp_checkout
    local_payload, local = _profile(root, root, root)
    payload, hosted = _hosted_profile(root, read_lines=checkout_reader(root))
    assert hosted == local
    assert {row[0] for row in hosted} >= {
        "src/tree.cpp::Tree::FindPairs",
        "src/tree.cpp::Grid::FindPairs",
    }
    assert payload["matched"] == local_payload["matched"]
    assert payload["skipped"] == local_payload["skipped"]


def test_without_a_reader_a_host_places_no_cpp_frame_by_name(cpp_checkout) -> None:
    payload, hosted = _hosted_profile(cpp_checkout)
    assert hosted == [] and payload["matched"] == 0


def test_a_dirty_profile_reads_nothing_through_a_host_reader(cpp_checkout) -> None:
    root = cpp_checkout
    asked: list[str] = []
    disk = checkout_reader(root)

    def read(rel: str):
        asked.append(rel)
        return disk(rel)

    _hosted_profile(root, dirty=True, read_lines=read)
    assert asked == []
