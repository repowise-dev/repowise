"""Native (C, C++) crash events from sentry-native, joined to the app that crashed.

The events are real: tests/fixtures/evidence/errors/native_app built with
sentry-native's crashpad backend, crashed on purpose, symbolicated by sentry.io
from uploaded debug files (README there). The app ran from /src/native-app; the
checkout here is a fresh commit of the same files, so each event's release is
rewritten to it.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from repowise.core.evidence.error_convert import _library_location, group_events
from repowise.core.evidence.profile_formats.error_run import RawFrame
from repowise.core.frame_resolver import ProfileFrame
from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import HealthFileMetric, Repository, WikiSymbol

FIXTURES = Path(__file__).parents[2] / "fixtures" / "evidence" / "errors"
RUNTIME_ROOT = "/src/native-app"
# The index's symbols for the app's source files, as `repowise init` wrote them.
SYMBOLS = [
    ("src/config.cpp", "load_config", "src.config.load_config", "function", 7, 11),
    ("src/faults.cpp", "crash_null", "src.faults.crash_null", "function", 21, 23),
    ("src/faults.cpp", "check_invariant", "src.faults.check_invariant", "function", 25, 27),
    ("src/faults.cpp", "lookup_index", "src.faults.lookup_index", "function", 29, 31),
    ("src/faults.cpp", "recent_loads", "src.faults.recent_loads", "function", 33, 39),
    ("src/faults.cpp", "run_fault", "src.faults.run_fault", "function", 41, 75),
    ("src/items.cpp", "find_widget", "src.items.find_widget", "function", 7, 9),
    ("src/items.cpp", "bucket_count", "src.items.bucket_count", "function", 11, 13),
    ("src/items.cpp", "gather_items", "src.items.gather_items", "function", 15, 21),
    ("src/items.cpp", "total_weight", "src.items.total_weight", "function", 23, 29),
    ("src/items.cpp", "Inventory", "src.items.Inventory.Inventory", "method", 31, 31),
    ("src/items.cpp", "restock", "src.items.Inventory.restock", "method", 33, 37),
    ("src/legacy.c", "make_records", "src.legacy.make_records", "function", 8, 14),
    ("src/legacy.c", "cmp_records", "src.legacy.cmp_records", "function", 16, 20),
    ("src/legacy.c", "sort_records", "src.legacy.sort_records", "function", 22, 25),
    ("src/legacy.c", "pick_record", "src.legacy.pick_record", "function", 27, 29),
    ("src/legacy.c", "parse_record", "src.legacy.parse_record", "function", 31, 34),
    ("src/main.cpp", "env_or", "src.main.env_or", "function", 12, 15),
    ("src/main.cpp", "init_sentry", "src.main.init_sentry", "function", 17, 31),
    ("src/main.cpp", "main", "src.main.main", "function", 33, 43),
    ("src/mathutil.h", "checked_ratio", "src.mathutil.checked_ratio", "function", 4, 7),
    ("src/stats.cpp", "average_load", "src.stats.average_load", "function", 5, 11),
    ("third_party/minijson/minijson.cpp", "find_value", "third_party.minijson.minijson.find_value", "function", 11, 18),
    ("third_party/minijson/minijson.cpp", "read_int", "third_party.minijson.minijson.read_int", "function", 20, 29),
]  # fmt: skip
# Per fault: every frame that joins, leaf first (a lambda's frame joins its function).
JOINED = {
    "F1": ["src/faults.cpp::crash_null", "src/faults.cpp::run_fault", "src/main.cpp::main"],
    "F2": ["src/faults.cpp::check_invariant", "src/faults.cpp::run_fault", "src/main.cpp::main"],
    "F3": ["src/faults.cpp::lookup_index", "src/faults.cpp::run_fault", "src/main.cpp::main"],
    "F4": ["src/config.cpp::load_config", "src/faults.cpp::run_fault", "src/main.cpp::main"],
    "F5": [
        "src/items.cpp::total_weight",
        "src/items.cpp::total_weight",
        "src/faults.cpp::run_fault",
        "src/main.cpp::main",
    ],
    "F6": [
        "src/legacy.c::cmp_records",
        "src/legacy.c::sort_records",
        "src/faults.cpp::run_fault",
        "src/main.cpp::main",
    ],
    "F7": ["src/legacy.c::parse_record", "src/faults.cpp::run_fault", "src/main.cpp::main"],
    "F8": [
        "src/mathutil.h::checked_ratio",
        "src/stats.cpp::average_load",
        "src/faults.cpp::run_fault",
        "src/main.cpp::main",
    ],
    "F9": ["src/items.cpp::Inventory::restock", "src/faults.cpp::run_fault", "src/main.cpp::main"],
}


def _truth() -> dict[tuple[str, str], dict]:
    rows = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))
    return {(r["file"], r["fault"]): r for r in rows if r["app"] == "native"}


@pytest.fixture
def checkout(tmp_path: Path) -> tuple[Path, str]:
    """The app's source committed and indexed: (root, commit)."""
    import git as gitpython

    shutil.copytree(FIXTURES / "native_app", tmp_path, dirs_exist_ok=True)
    repo = gitpython.Repo.init(tmp_path)
    with repo.config_writer() as cw:
        cw.set_value("user", "name", "Alice")
        cw.set_value("user", "email", "alice@example.com")
        cw.set_value("core", "autocrlf", "false")
    repo.index.add(
        [
            p.relative_to(tmp_path).as_posix()
            for p in tmp_path.rglob("*")
            if p.is_file() and ".git" not in p.parts
        ]
    )
    commit = repo.index.commit("app").hexsha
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
                for path in sorted({s[0] for s in SYMBOLS}):
                    session.add(HealthFileMetric(repository_id="r1", file_path=path))
                for path, name, qualified, kind, start, end in SYMBOLS:
                    sid = f"{path}::{'Inventory::' if kind == 'method' else ''}{name}"
                    session.add(
                        WikiSymbol(
                            repository_id="r1",
                            file_path=path,
                            symbol_id=sid,
                            name=name,
                            qualified_name=qualified,
                            kind=kind,
                            start_line=start,
                            end_line=end,
                            language="c" if path.endswith(".c") else "cpp",
                        )
                    )
        finally:
            await engine.dispose()

    asyncio.run(build())
    return tmp_path, commit


def _ingest(root: Path, data: bytes) -> list:
    from sqlalchemy import select

    from repowise.core.evidence.add import ingest_evidence
    from repowise.core.persistence.models import EvidenceErrorGroup

    async def run() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                await ingest_evidence(
                    session,
                    repo,
                    data,
                    repo_path=root,
                    checkout_root=root,
                    workload="sentry:sentry.io/acme/native",
                    workload_class=None,
                    runtime_root=RUNTIME_ROOT,
                )
                rows = (await session.execute(select(EvidenceErrorGroup))).scalars().all()
                return list(rows)
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _events() -> list[dict]:
    text = (FIXTURES / "sentry" / "events_native.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _tag(event: dict, key: str) -> str | None:
    return next((t["value"] for t in event["tags"] if t["key"] == key), None)


def _at(event: dict, commit: str) -> dict:
    """*event* as if its release were *commit* (the checkout's)."""
    return {**event, "release": {"version": commit}}


def _frames(event: dict) -> list[dict]:
    return event["entries"][0]["data"]["values"][0]["stacktrace"]["frames"]


def _joined(row) -> list[str]:
    return [f["symbol_id"] for f in json.loads(row.frames_json) if f["symbol_id"]]


@pytest.mark.parametrize("fault", sorted(JOINED))
def test_symbolicated_crash_names_its_function_and_every_app_frame(checkout, fault) -> None:
    root, commit = checkout
    event = next(e for e in _events() if _tag(e, "fault") == fault)
    truth = _truth()[("sentry/events_native.jsonl", f"NATIVE{fault}")]
    (row,) = _ingest(root, json.dumps(_at(event, commit)).encode())
    raised = truth["raised_in"]
    want = f"{raised['file']}::{raised['function']}"
    assert row.raised_symbol_id == want and row.raised_reason is None
    assert _joined(row) == JOINED[fault]
    # A crash's type is its signal: the code and faulting address are dropped.
    assert row.exc_type in ("SIGSEGV", "SIGABRT", "SIGFPE")


def test_issue_export_places_symbolicated_issues_and_no_stripped_one(checkout) -> None:
    root, commit = checkout
    export = json.loads(
        (FIXTURES / "sentry" / "issues_export_native.json").read_text(encoding="utf-8")
    )
    built = "f7a053b5d89e66cf9c629c851183b55e746ab20c"
    text = json.dumps(export).replace(built, commit)
    rows = _ingest(root, text.encode())
    truth = _truth()
    by_fault = {}
    for issue in export["issues"]:
        sample = issue["sample"]
        stripped = _tag(sample, "pass") in ("N4", "N4b")
        by_fault[issue["id"]] = (_tag(sample, "fault"), stripped)
    assert len(rows) == len(export["issues"]) == 12
    for row in rows:
        fault, stripped = by_fault[row.group_key.rsplit(":", 1)[1]]
        if stripped:
            assert row.raised_symbol_id is None and _joined(row) == []
            continue
        raised = truth[("sentry/issues_export_native.json", f"NATIVE{fault}")]["raised_in"]
        assert row.raised_symbol_id == f"{raised['file']}::{raised['function']}"
        assert _joined(row) == JOINED[fault]


@pytest.mark.parametrize("name", ["event_native_unsymbolicated.json", "event_native_stripped.json"])
def test_crash_without_debug_files_places_nothing(checkout, name) -> None:
    root, commit = checkout
    event = json.loads((FIXTURES / "sentry" / name).read_text(encoding="utf-8"))
    (row,) = _ingest(root, json.dumps(_at(event, commit)).encode())
    assert row.raised_symbol_id is None and _joined(row) == []


@pytest.mark.parametrize("module", ["/out/debug/native_app", "/opt/app/libm.so"])
def test_frame_without_a_file_in_the_apps_own_module_stops_raised_in(checkout, module) -> None:
    root, commit = checkout
    event = _at(next(e for e in _events() if _tag(e, "fault") == "F7"), commit)
    leaf = _frames(event)[-1]
    assert leaf["package"] == "libc.so.6" and leaf["absPath"] is None
    # The same address in the app's own module (even one named like a runtime)
    # may be the app's code built without line tables: it stops, and the
    # caller is never named instead.
    leaf["package"] = module
    (row,) = _ingest(root, json.dumps(event).encode())
    assert row.raised_symbol_id is None and row.raised_reason == "outside_root"
    assert _joined(row) == [
        "src/legacy.c::parse_record",
        "src/faults.cpp::run_fault",
        "src/main.cpp::main",
    ]


@pytest.mark.parametrize("trust", ["scan", "cfiscan"])
def test_frames_from_a_stack_scan_outward_are_never_joined(checkout, trust) -> None:
    root, commit = checkout
    event = _at(next(e for e in _events() if _tag(e, "fault") == "F1"), commit)
    frames = _frames(event)  # caller first
    caller = next(f for f in frames if f["function"] == "run_fault")
    caller["trust"] = trust
    (row,) = _ingest(root, json.dumps(event).encode())
    assert row.raised_symbol_id == "src/faults.cpp::crash_null"
    assert _joined(row) == ["src/faults.cpp::crash_null"]


def test_a_projects_in_app_rules_are_kept(checkout) -> None:
    root, commit = checkout
    event = _at(next(e for e in _events() if _tag(e, "fault") == "F4"), commit)
    for frame in _frames(event):
        frame["inApp"] = frame["function"] == "load_config"
    (row,) = _ingest(root, json.dumps(event).encode())
    assert row.raised_symbol_id == "src/config.cpp::load_config"
    # Frames the rules call not in-app stay libraries, even inside the root.
    assert _joined(row) == ["src/config.cpp::load_config"]


def _native(package: str = "", path: str = "", platform: str = "native") -> RawFrame:
    return RawFrame(function="f", abs_path=path, platform=platform, package=package)


@pytest.mark.parametrize(
    ("frame", "library"),
    [
        (_native("libc.so.6"), True),
        (_native("/usr/lib/x86_64-linux-gnu/libstdc++.so.6"), True),
        (_native("/lib64/ld-linux-x86-64.so.2"), True),
        (_native("/usr/lib/system/libsystem_kernel.dylib"), True),
        (_native("C:\\Windows\\System32\\KERNELBASE.dll"), True),
        (_native("C:\\Windows\\System32\\vcruntime140_1.dll"), True),
        (_native("/lib/x86_64-linux-gnu/libc-2.31.so"), True),
        (_native("/usr/lib/libc++.1.dylib"), True),
        (_native("/usr/lib/libobjc.A.dylib"), True),
        (_native("", "/usr/include/c++/13/bits/stl_vector.h"), True),
        (_native("", "/Applications/Xcode.app/Contents/Developer/usr/include/c++/v1/vector"), True),
        (
            _native(
                "",
                "C:/Program Files/Microsoft Visual Studio/2022/VC/Tools/MSVC/14.38/include/vector",
            ),
            True,
        ),
        # Any other module may be the repository's own: never looked past.
        (_native("/usr/lib/x86_64-linux-gnu/libssl.so.3"), False),
        (_native("/opt/app/libm.so"), False),
        (_native("C:/Games/Acme/kernel32.dll"), False),
        (_native("/app/libgame.so"), False),
        (_native(""), False),
        (_native("", "/src/native-app/src/faults.cpp"), False),
        # Only native frames: a Python frame naming a module is not judged by it.
        (_native("libc.so.6", platform="python"), False),
    ],
)
def test_native_library_locations(frame: RawFrame, library: bool) -> None:
    pf = ProfileFrame(frame.abs_path, 1, "cpp", frame.function)
    assert _library_location(frame, pf) is library


def test_crashes_with_no_file_or_function_are_not_one_group(tmp_path: Path) -> None:
    from repowise.core.evidence.profile_formats.error_run import ErrorGroup, ErrorSample

    def crash(event: str, package: str) -> ErrorGroup:
        frames = (_native(package), replace(_native(package), trust="cfi"))
        frames = tuple(replace(f, function="") for f in frames)
        sample = ErrorSample(event=event, at=None, frames=frames)
        return ErrorGroup(
            None, None, None, "SIGSEGV", False, "fatal", None, 1, None, None, None, "events", sample
        )

    keyed, dropped = group_events(
        [crash("a" * 32, "/app/game"), crash("b" * 32, "/app/game")], str(tmp_path)
    )
    assert dropped == 0 and sorted(key for _, _, key in keyed) == [
        f"event:{'a' * 32}",
        f"event:{'b' * 32}",
    ]


def test_a_nameless_frame_off_native_reads_as_before(tmp_path: Path) -> None:
    from repowise.core.evidence.error_convert import fingerprint_frames
    from repowise.core.evidence.profile_formats.error_run import ErrorSample

    frame = RawFrame(in_app=True, platform="python")
    (read,) = fingerprint_frames(ErrorSample(event=None, at=None, frames=(frame,)), str(tmp_path))
    assert read["in_app"] is True


def test_unsymbolicated_crashes_read_from_one_file_stay_apart() -> None:
    from repowise.core.evidence.profile_formats.sentry import read_events

    text = (FIXTURES / "sentry" / "event_native_unsymbolicated.json").read_text(encoding="utf-8")
    event = json.loads(text)
    twin = {**event, "eventID": "e" * 32}
    run = read_events(_jsonl(event, twin))
    assert sorted(g.sample.event for g in run.groups) == sorted([event["eventID"], "e" * 32])
    # Two symbolicated events with one stack still merge: one group, two events.
    named = _events()[0]
    (group,) = read_events(_jsonl(named, {**named, "eventID": "f" * 32})).groups
    assert group.count == 2


def _jsonl(*events: dict) -> bytes:
    return "".join(json.dumps(e) + "\n" for e in events).encode()


def test_frames_past_a_stack_scan_never_split_a_group(tmp_path: Path) -> None:
    from repowise.core.evidence.error_convert import fingerprint_frames
    from repowise.core.evidence.error_groups import fingerprint
    from repowise.core.evidence.profile_formats.sentry import event_sample

    event = next(e for e in _events() if _tag(e, "fault") == "F1")
    outer = _frames(event)[0]  # the outermost frame
    assert outer["trust"] == "scan"

    def key(name: str) -> str:
        outer["function"] = name
        sample = event_sample(event)
        return fingerprint("SIGSEGV", fingerprint_frames(sample, RUNTIME_ROOT))

    assert key("main") == key("init_sentry")
