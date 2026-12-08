"""Kotlin and C# production errors from Sentry and OpenTelemetry, joined to the app that raised them.

The events are real: tests/fixtures/evidence/errors/kotlin_app (Spring Boot, Kotlin) and dotnet_app
(ASP.NET Core minimal API, .NET 8) ran on Modal with twelve planted faults each, reported by the Sentry
SDKs and by OpenTelemetry (the Java agent; the .NET SDK) (README there). The checkout here is a fresh
commit of the same files, so each event's release is rewritten to it. The index's symbols are the ones
`repowise init` wrote for the app.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest

from repowise.core.persistence import create_session_factory, get_session
from repowise.core.persistence.database import create_engine, init_db
from repowise.core.persistence.models import HealthFileMetric, Repository, WikiSymbol

FIXTURES = Path(__file__).parents[2] / "fixtures" / "evidence" / "errors"
APPS = {
    "kotlin": ("58259171dc06b739dd7852e6257f9b9ecb0a7240", None),
    "dotnet": ("a346188ac470ddb4ba7ebfaed69f2391280f3c3c", "/work/repo"),
}
SOURCES = {
    "sentry": "sentry/events_{lang}.jsonl",
    "traces": "otlp/traces_{lang}.json",
    "logs": "otlp/logs_{lang}.json",
}


def _truth(lang: str) -> dict[str, dict]:
    rows = json.loads((FIXTURES / "ground_truth.json").read_text(encoding="utf-8"))
    app = {"kotlin": "k1", "dotnet": "d1"}[lang]
    return {
        r["fault"]: r
        for r in rows
        if r["app"] == app and r["file"] == SOURCES["sentry"].format(lang=lang)
    }


def _checkout(tmp_path: Path, lang: str) -> tuple[Path, str]:
    """The app's source committed and indexed: (root, commit)."""
    import git as gitpython

    shutil.copytree(FIXTURES / f"{lang}_app", tmp_path, dirs_exist_ok=True)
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
    symbols = json.loads((FIXTURES / f"index_symbols_{lang}.json").read_text(encoding="utf-8"))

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
                for path in sorted({s["file_path"] for s in symbols}):
                    session.add(HealthFileMetric(repository_id="r1", file_path=path))
                for s in symbols:
                    session.add(WikiSymbol(repository_id="r1", **s))
        finally:
            await engine.dispose()

    asyncio.run(build())
    return tmp_path, commit


def _ingest(root: Path, data: bytes, runtime_root: str | None) -> list:
    from sqlalchemy import select

    from repowise.core.evidence.add import ingest_evidence
    from repowise.core.persistence.models import EvidenceErrorGroup

    async def run() -> list:
        engine = create_engine(f"sqlite+aiosqlite:///{root / '.repowise' / 'wiki.db'}")
        try:
            async with get_session(create_session_factory(engine)) as session:
                repo = await session.get(Repository, "r1")
                result = await ingest_evidence(
                    session,
                    repo,
                    data,
                    repo_path=root,
                    checkout_root=root,
                    workload="app",
                    workload_class=None,
                    runtime_root=runtime_root,
                )
                query = select(EvidenceErrorGroup).where(
                    EvidenceErrorGroup.run_id == result["run_id"]
                )
                return list((await session.execute(query)).scalars().all())
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _joined(row) -> list[str]:
    return [f["symbol_id"] for f in json.loads(row.frames_json) if f["symbol_id"]]


def _records(lang: str, source: str) -> dict[str, str]:
    """Each planted fault's record of *source* as a file of its own, by fault id."""
    text = (FIXTURES / SOURCES[source].format(lang=lang)).read_text(encoding="utf-8")
    if source == "sentry":
        return {
            json.loads(line)["tags"]["fault"]: line for line in text.splitlines() if line.strip()
        }
    doc = json.loads(text)
    (key,) = doc
    (resource,) = doc[key]
    scopes_key = "scopeSpans" if key == "resourceSpans" else "scopeLogs"
    out = {}
    for scope in resource[scopes_key]:
        (item,) = next(v for k, v in scope.items() if k != "scope")
        fault = next(
            a["value"]["stringValue"] for a in item["attributes"] if a["key"] == "test.fault"
        )
        out[fault] = json.dumps({key: [{**resource, scopes_key: [scope]}]})
    return out


@pytest.mark.parametrize("lang", sorted(APPS))
@pytest.mark.parametrize("source", sorted(SOURCES))
def test_each_planted_fault_names_its_function_and_only_right_frames(
    tmp_path, lang, source
) -> None:
    built, runtime_root = APPS[lang]
    root, commit = _checkout(tmp_path, lang)
    truth = _truth(lang)
    records = _records(lang, source)
    assert sorted(records) == sorted(truth)
    for fault, record in records.items():
        (row,) = _ingest(root, record.replace(built, commit).encode(), runtime_root)
        want = truth[fault]
        if want["expect"] == "join":
            assert row.raised_symbol_id == want["symbol_id"], fault
            assert _joined(row) and set(_joined(row)) <= set(want["frames"]), fault
        else:
            assert row.raised_symbol_id is None and _joined(row) == [], fault


@pytest.mark.parametrize("lang", sorted(APPS))
@pytest.mark.parametrize(
    "release",
    ["", "0123456789abcdef0123456789abcdef01234567", "app@1.2.3"],
    ids=["unset", "unknown_sha", "not_a_sha"],
)
def test_no_frame_joins_without_a_release_of_the_checkout(tmp_path, lang, release) -> None:
    _built, runtime_root = APPS[lang]
    root, _commit = _checkout(tmp_path, lang)
    lines = (
        (FIXTURES / SOURCES["sentry"].format(lang=lang)).read_text(encoding="utf-8").splitlines()
    )
    events = []
    for line in lines:
        event = json.loads(line)
        if release:
            event["release"] = release
        else:
            event.pop("release", None)
        events.append(json.dumps(event))
    rows = _ingest(root, "\n".join(events).encode(), runtime_root)
    assert len(rows) == 12
    assert all(r.raised_symbol_id is None and _joined(r) == [] for r in rows)


@pytest.mark.parametrize(
    ("text", "written"),
    [
        (
            "async Task<int> InventoryService.CheckStockAsync(string sku)",
            ("InventoryService", "CheckStockAsync", False),
        ),
        ("T TypedCache.Coerce<T>(object value, T fallback)", ("TypedCache", "Coerce", False)),
        (
            "object ReportService.Summarize(string region)+(SaleLine x) => { }",
            ("ReportService", "Summarize", True),
        ),
        (
            "decimal ShippingService.Quote(string zone)+RateFor(int band)",
            ("ShippingService", "Quote", True),
        ),
        ("Dictionary<string, int> Repo.Load(int a, (int, string) b)", ("Repo", "Load", False)),
        ("D1.Services.ReportService.<>c.<Summarize>b__1_1", ("ReportService", "Summarize", True)),
        ("D1.Services.ShippingService.<Quote>g__RateFor|0_0", ("ShippingService", "Quote", True)),
        (
            "D1.Services.InventoryService.<CheckStockAsync>d__3.MoveNext",
            ("InventoryService", "CheckStockAsync", False),
        ),
        ("D1.Services.TypedCache.Coerce[T]", ("TypedCache", "Coerce", False)),
        ("D1.Services.Catalog.Indexer.Lookup", ("Indexer", "Lookup", False)),
        ("D1.Models.Money..ctor", ("Money", "Money", False)),
        # Top-level statements and static initializers name no source method.
        ("void Program.<Main>$(string[] args)+(string component) => { }", None),
        ("Program.<>c.<<Main>$>b__0_16", None),
        ("D1.X.<.cctor>b__0_0", None),
        ("", None),
        ("a ) (", None),
        ("Shop.Repo`1.Get", None),
        ("Shop.Svc.<<Run>b__0_0>b__0_1", None),
    ],
)
def test_dotnet_error_frame_names(text, written) -> None:
    from repowise.core.frame_resolver import _clr_written

    assert _clr_written(text) == written


@pytest.mark.parametrize(
    ("function", "outcome"),
    [
        ("object OrderService.GetOrder(int id)", "joined"),
        ("D1.Services.OrderService.GetOrder", "joined"),
        ("object OrderService.Cancel(int id)", "second_signal_mismatch"),  # another method's name
        ("object Billing.GetOrder(int id)", "second_signal_mismatch"),  # another type's
        ("void Program.<Main>$(string[] args)+(int id) => { }", "no_second_signal"),
        ("object OrderService.Find(int id)", "ambiguous"),  # two overloads on one line
    ],
)
def test_a_dotnet_error_frame_joins_the_function_holding_its_line_only_by_its_name(
    function, outcome
) -> None:
    from repowise.core.frame_resolver import ProfileFrame, _csharp_executing
    from repowise.core.workspace.repo_index import IndexedSymbol

    symbols = [
        IndexedSymbol(
            symbol_id="Services/OrderService.cs::OrderService::GetOrder", name="GetOrder",
            qualified_name="Services.OrderService.OrderService.GetOrder", kind="method", signature="",
            file_path="Services/OrderService.cs", start_line=12, end_line=20, visibility="",
        )
    ] + [
        IndexedSymbol(
            symbol_id=f"Services/OrderService.cs::OrderService::Find#{i}", name="Find",
            qualified_name="Services.OrderService.OrderService.Find", kind="method", signature="",
            file_path="Services/OrderService.cs", start_line=30, end_line=30, visibility="",
        )
        for i in (1, 2)
    ]  # fmt: skip
    line = 30 if "Find" in function else 16
    got = _csharp_executing(
        ProfileFrame("/work/repo/Services/OrderService.cs", line, "csharp", function), symbols
    )
    assert (got if isinstance(got, str) else "joined") == outcome
