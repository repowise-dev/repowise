"""A host with the index and no clone places frames on its own reader of the indexed code.

``read_text`` on ``store_evidence``, ``ingest_evidence`` and ``ingest_batch``:
the paths it is asked for are put under the repository root first, and nothing
is read unless the code that ran reads the same as the indexed code.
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


def _text(root: Path):
    """A host's reader of the indexed code, here the checkout's files."""

    def read(rel: str) -> str | None:
        path = root / rel
        return path.read_text(encoding="utf-8") if path.is_file() else None

    return read


def _recording(root: Path, asked: list[str]):
    disk = _text(root)

    def read(rel: str) -> str | None:
        asked.append(rel)
        return disk(rel)

    return read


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
        "src/..",
        "dir/../D:/outside.js",
        "dir\\..\\d:\\outside.js",
    ],
)
def test_a_path_outside_the_root_is_refused_before_the_reader_is_asked(rel: str) -> None:
    asked: list[str] = []
    read = _indexed_reader(lambda p: asked.append(p) or "x", True)
    assert _repo_relative(rel) is None
    assert read(rel) is None
    assert asked == []


def test_a_path_under_the_root_is_asked_for_once_in_its_normal_form() -> None:
    asked: list[str] = []
    read = _indexed_reader(lambda p: asked.append(p) or "x\fy\r\nz", True)
    # Split as the checkout's text is: a form feed is no line break.
    assert read("src/./items.cpp") == ["x\fy", "z"]
    assert read("src\\items.cpp") == ["x\fy", "z"]
    assert read("lib/../src/items.cpp") == ["x\fy", "z"]
    assert asked == ["src/items.cpp"]


def test_nothing_is_asked_for_when_what_differs_is_unknown() -> None:
    asked: list[str] = []
    read = _indexed_reader(lambda p: asked.append(p) or "x", False)
    assert read("src/main.cpp") is None
    assert asked == []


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


def _hosted(root: Path, data: bytes, read_text) -> list[dict]:
    return _rows(
        root,
        data,
        checkout_root=root / "no-checkout",
        require_checkout=False,
        history=read_commit_chain(root, _head(root)),
        read_text=read_text,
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
    hosted = _hosted(root, data, _text(root))
    # Each add is its own run (the stores differ in checkout): compare the last group.
    assert hosted[-1] == local[-1]
    assert _joined_ids(hosted[-1]) == JOINED[fault]


def test_a_reader_given_with_a_checkout_places_what_the_checkout_does(checkout) -> None:  # noqa: F811
    root, commit = checkout
    event = next(e for e in _events() if _tag(e, "fault") == "F9")
    data = json.dumps(_at(event, commit)).encode()
    local = _rows(root, data, checkout_root=root)
    injected = _rows(root, data, checkout_root=root, read_text=_text(root))
    assert injected[-1] == local[-1]


def _joined_ids(row: dict) -> list[str]:
    return [f["symbol_id"] for f in json.loads(row["frames_json"]) if f["symbol_id"]]


def _convert_hosted(root: Path, index: str, group, read_text) -> dict:
    """*group* converted the way a host with the chain and no clone converts it."""
    from repowise.core.evidence.add import _error_commit_code
    from repowise.core.evidence.error_convert import convert_errors
    from repowise.core.evidence.profile_formats.error_run import ErrorRun
    from tests.unit.evidence.test_error_convert import WINDOW

    chain = read_commit_chain(root, index)
    reader = None if read_text is None else _indexed_reader(read_text, True)

    def code_for(commit: str):
        return _error_commit_code(None, index, frozenset(), commit, history=chain, indexed=reader)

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
    assert _frames(_convert_hosted(root, new, group, _text(root))) == local
    assert _frames(_convert_hosted(root, new, group, None)) != local


def test_a_release_with_a_changed_file_reads_nothing_through_a_host_reader(indexed) -> None:  # noqa: F811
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
    group = _group(
        (
            _frame("getUser", "app/users.js", 2, root=root, platform="node"),
            _frame("listUsers", "app/list.js", 2, root=root, platform="node"),
        ),
        released,
    )
    asked: list[str] = []
    changed, unchanged = _frames(_convert_hosted(root, index, group, _recording(root, asked)))
    # The indexed text of the unchanged file is the release's, but a changed
    # file's could still steer where frames land: nothing is read.
    assert asked == []
    assert changed["reason"] == "changed_since_release"
    assert unchanged.get("function") is None


# --- a profile ---------------------------------------------------------------------


# Two indexed classes' methods make ``eng`` the repo's namespace (``place_cpp_frames``).
COLLAPSED = (
    b"main;eng::Tree::FindPairs 3\n"
    b"main;eng::Grid::FindPairs 1\n"
    b"main;eng::Tree::FindPairs;eng::Tree::FindPairs::{lambda(int)#1}::operator() 2\n"
)


#: Second definitions of both methods: with them, each name is ambiguous.
COPY = b"""namespace eng {
void Tree::FindPairs(int n) const { (void)n; }
void Grid::FindPairs(int n) const { (void)n; }
}
"""


def _cpp_symbols(sources: dict[str, bytes]) -> dict[str, list]:
    from repowise.core.ingestion.parser import ASTParser
    from tests.unit.ingestion.parser._helpers import _make_file_info

    return {
        rel: ASTParser().parse_file(_make_file_info(rel, "cpp"), src).symbols
        for rel, src in sources.items()
    }


def _commit_all(repo, root: Path, sources: dict[str, bytes], message: str) -> str:
    for rel, src in sources.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(src)
    repo.index.add(sorted(sources))
    return repo.index.commit(message).hexsha


def _index_cpp(root: Path, sources: dict[str, bytes], commit: str) -> None:
    """*sources*' symbols stored as an index of *root* at *commit*."""
    from repowise.core.persistence.database import init_db
    from repowise.core.persistence.models import HealthFileMetric, WikiSymbol

    async def build() -> None:
        (root / ".repowise").mkdir(exist_ok=True)
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            await init_db(engine)
            async with get_session(create_session_factory(engine)) as session:
                session.add(
                    Repository(id="r1", name="t", local_path=str(root), url="", head_commit=commit)
                )
                await session.flush()
                for rel, symbols in _cpp_symbols(sources).items():
                    session.add(HealthFileMetric(repository_id="r1", file_path=rel))
                    # The index keeps one row per id (other.cpp declares sTwice in two namespaces).
                    for sym in {s.id: s for s in reversed(symbols)}.values():
                        session.add(
                            WikiSymbol(
                                repository_id="r1",
                                file_path=rel,
                                symbol_id=sym.id,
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


def _git_repo(root: Path):
    import git as gitpython

    repo = gitpython.Repo.init(root)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
        cw.set_value("core", "autocrlf", "false")
    return repo


@pytest.fixture
def cpp_checkout(tmp_path: Path) -> Path:
    """test_cpp_collapsed's sources committed and indexed."""
    from tests.unit.evidence.test_cpp_collapsed import SOURCES

    repo = _git_repo(tmp_path)
    commit = _commit_all(repo, tmp_path, SOURCES, "engine")
    repo.close()
    _index_cpp(tmp_path, SOURCES, commit)
    return tmp_path


def _profile(
    root: Path,
    checkout_root: Path,
    repo_path: Path,
    dirty: bool | None = None,
    commit: str | None = None,
    **options,
) -> tuple[dict, list]:
    prepared = prepare_evidence_files(
        [("stacks.txt", COLLAPSED)],
        checkout_root=checkout_root,
        commit=commit or _head(root),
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
    options.setdefault("commit", _head(root))
    return _profile(root, Path(RUNNER), root / "no-checkout", history=chain, **options)


def test_a_host_reader_places_a_collapsed_cpp_stack_as_the_checkout_does(cpp_checkout) -> None:
    root = cpp_checkout
    local_payload, local = _profile(root, root, root)
    payload, hosted = _hosted_profile(root, read_text=_text(root))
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
    asked: list[str] = []
    _hosted_profile(cpp_checkout, dirty=True, read_text=_recording(cpp_checkout, asked))
    assert asked == []


def test_a_profile_at_a_commit_no_file_differs_from_is_read(tmp_path: Path) -> None:
    from tests.unit.evidence.test_cpp_collapsed import SOURCES

    repo = _git_repo(tmp_path)
    ran = _commit_all(repo, tmp_path, SOURCES, "engine")
    index = repo.index.commit("empty").hexsha
    repo.close()
    _index_cpp(tmp_path, SOURCES, index)

    _, local = _profile(tmp_path, tmp_path, tmp_path, commit=ran)
    payload, hosted = _hosted_profile(tmp_path, commit=ran, read_text=_text(tmp_path))
    assert payload["commit_checked"] is True
    assert hosted == local
    assert "src/tree.cpp::Tree::FindPairs" in {row[0] for row in hosted}


def test_a_profile_at_a_commit_with_a_changed_file_reads_nothing(tmp_path: Path) -> None:
    """Read as indexed or as missing, the changed file could decide where an
    unchanged file's frames land (here a second definition of each method)."""
    from tests.unit.evidence.test_cpp_collapsed import SOURCES

    sources = {**SOURCES, "src/tree_copy.cpp": COPY}
    repo = _git_repo(tmp_path)
    ran = _commit_all(repo, tmp_path, sources, "engine")
    later = {**sources, "src/tree.cpp": SOURCES["src/tree.cpp"] + b"// later\n"}
    index = _commit_all(repo, tmp_path, later, "later")
    repo.close()
    _index_cpp(tmp_path, later, index)

    asked: list[str] = []
    payload, hosted = _hosted_profile(tmp_path, commit=ran, read_text=_recording(tmp_path, asked))
    assert payload["commit_checked"] is True and asked == []
    assert hosted == []


def test_a_batch_hands_the_reader_on(monkeypatch) -> None:
    from repowise.core.evidence import add
    from repowise.core.evidence.sources import SourceBatch

    seen: dict = {}

    async def ingest(*args, **kwargs):
        seen.update(kwargs)
        return {"stored": True}

    class Session:
        def begin_nested(self):
            return self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def reader(rel: str) -> str | None:
        return None

    monkeypatch.setattr(add, "ingest_evidence", ingest)
    batch = SourceBatch(
        kind="error_event",
        workload="sentry:sentry.io/acme/api",
        workload_class=None,
        commit=None,
        data=b"{}",
        format="sentry-events",
    )
    asyncio.run(add.ingest_batch(Session(), object(), batch, repo_path=Path("."), read_text=reader))
    assert seen["read_text"] is reader


@pytest.mark.parametrize("dirty", [False, True])
def test_an_error_file_said_to_be_dirty_reads_nothing(indexed, monkeypatch, dirty) -> None:  # noqa: F811
    from repowise.core.evidence import add
    from tests.unit.evidence.test_error_convert import _export

    root, _, new = indexed
    seen: dict = {}
    convert = add._convert_errors

    async def spy(*args):
        seen["indexed"] = args[-1]
        return await convert(*args)

    monkeypatch.setattr(add, "_convert_errors", spy)
    asked: list[str] = []
    _rows(
        root,
        _export(new, root),
        checkout_root=root / "no-checkout",
        require_checkout=False,
        history=read_commit_chain(root, new),
        dirty=dirty,
        read_text=_recording(root, asked),
    )
    assert (seen["indexed"]("app/db.py") is None) is dirty
    assert asked == ([] if dirty else ["app/db.py"])


def test_a_checkout_git_could_not_check_for_edits_reads_nothing(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from repowise.core.evidence.add import _CodeState, _profile_indexed_reader

    sha = "a" * 40
    unknown = _CodeState(None)
    asked: list[str] = []

    def read(rel: str) -> str:
        asked.append(rel)
        return "x"

    def reader(root: Path):
        prepared = SimpleNamespace(commit=sha, checkout_root=root)
        return _profile_indexed_reader(read, prepared, sha, unknown, None)

    # A checkout is there, so "no edits known" is git failing, not a clean clone.
    assert reader(tmp_path)("a.py") is None and asked == []
    assert reader(tmp_path / "no-checkout")("a.py") == ["x"]
