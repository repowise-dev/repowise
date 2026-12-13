"""The performance routes' response models change nothing on the wire.

The routes serialized plain dicts before they declared models. Each case here
asks the app and a twin that mounts the same endpoints with no model for the
same URL, and the bodies must match byte for byte: key order, explicit nulls
and omitted keys included. A second check validates every body and fails on a
key no model declares, and on a declared field no body ever carried, so the
store below keeps exercising the whole contract.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel, TypeAdapter
from sqlalchemy import select, update

from repowise.core.analysis import finding_registry
from repowise.core.analysis.finding_registry import LanguageGate
from repowise.core.analysis.health.models import HealthFindingData, Severity
from repowise.core.analysis.health.perf.actionability import MEASURED_HOTSPOT
from repowise.core.analysis.health.perf.opportunities import (
    PERFORMANCE_MODEL_VERSION,
    _measured_hotspot,
    link_performance_findings,
)
from repowise.core.persistence import crud
from repowise.core.persistence.models import PerformanceOpportunity, PerformanceSummary
from repowise.server.schemas import performance as wire
from tests.unit.persistence.helpers import insert_repo
from tests.unit.persistence.test_measured_costs import (
    NOW,
    _hot,
    _seed_code,
    _two_startup_causes,
)
from tests.unit.persistence.test_measured_costs import _finding as _health_finding

_PREFIX = "/api/repos/{repo_id}/health/performance-opportunities"
_EVERYTHING = {"context": "all", "actionability": "all", "proof": "all", "role": "all"}


@pytest.fixture(autouse=True)
def _gates(monkeypatch):
    """Java held back, C# served as a preview, so both labels are on the wire."""
    monkeypatch.setattr(
        finding_registry,
        "LANGUAGE_GATES",
        (
            LanguageGate("performance", "java", 0.2, "test sample", "2026-10-15", "test"),
            LanguageGate(
                "performance",
                "csharp",
                0.4,
                "test sample",
                "2026-10-15",
                "test",
                state="preview",
            ),
        ),
    )


def _finding(path: str, line: int, nodes: list[str], marker: str = "io_in_loop", **details):
    return HealthFindingData(
        biomarker_type=marker,
        severity=Severity.MEDIUM,
        file_path=path,
        function_name="run",
        line_start=line,
        line_end=line,
        details={
            "boundary_kind": "db",
            "cross_function": True,
            "path": nodes,
            "resolution_basis": "reliable-edge",
            "loop_magnitude": "grows_with_data",
            **details,
        },
        health_impact=0.0,
        reason="Database work repeats for every loop iteration.",
        dimension="performance",
    )


def _static_findings() -> list[HealthFindingData]:
    shared = ["src/shared.py::load", "src/db.py::fetch"]
    return [
        _finding("src/a.py", 10, ["src/a.py::run", *shared]),
        _finding("src/b.py", 20, ["src/b.py::run", *shared]),
        # A second cause on the same line: each lists the other as a sibling.
        _finding("src/b.py", 20, ["src/b.py::run", *shared], marker="serial_await_in_loop"),
        _finding("src/owners.py", 12, [], batch_form='.in_("id", keys)', batch_equivalent=True),
        _finding("tests/test_db.py", 30, ["tests/test_db.py::run", "src/db.py::fetch"]),
        _finding("src/Billing.java", 10, ["src/Billing.java::run", "src/db.py::fetch"]),
        _finding("src/Ledger.cs", 10, ["src/Ledger.cs::Run", "src/db.py::fetch"]),
        # A detector's raw details: a hop it could not name and no resolution basis.
        _finding(
            "src/raw.py", 7, ["src/raw.py::run", None, "src/db.py::fetch"], resolution_basis=None
        ),
        # More observations than a queue row carries inline, so its evidence pages.
        *(
            _finding(
                f"src/jobs/j{i}.py",
                5,
                [f"src/jobs/j{i}.py::run", "src/sync.py::push", "src/db.py::write"],
            )
            for i in range(9)
        ),
    ]


async def _seed(app) -> dict[str, str]:
    """Three repositories: one with every kind of cause, one whose stored rows
    trail the current model, and one never analyzed."""
    async with app.state.session_factory() as session:
        full = await insert_repo(session, name="full", local_path="/tmp/full")
        static = _static_findings()
        link_performance_findings(static)
        await crud.save_health_findings(session, full.id, static)
        # Runtime evidence: a leading workload, and the measured hotspot it minted.
        await _seed_code(session, full.id)
        await _two_startup_causes(session, full.id, evidence=True)
        # A cause a leading workload ranked below the lead bar: measured, not confirmed.
        ranked = _health_finding(full.id, 45, None)
        ranked.file_path = "src/svc.py"
        ranked.function_name = "mid"
        ranked.details_json = json.dumps(
            {"boundary_kind": "db", "role_owner": "src/svc.py::mid", "execution_role": "request"}
        )
        session.add(ranked)
        await crud.replace_workload_hotness(
            session,
            full.id,
            [
                {**_hot("load", rank=2), "tier": "lead_candidate"},
                {**_hot("x"), "symbol_id": "src/svc.py::zzz_measured", "tier": "lead_candidate"},
                {**_hot("y", rank=3), "symbol_id": "src/svc.py::mid"},
            ],
        )
        await crud.replace_symbol_hotness(
            session,
            full.id,
            [
                {
                    **_hot("load", rank=2),
                    "tier": "lead_candidate",
                    "workload_name": "w-r1",
                    "workload_class": "entry_point",
                    "measured_at": NOW,
                }
            ],
        )
        await crud.finalize_performance_opportunities(session, full.id, analyzed_commit="a" * 40)

        stale = await insert_repo(session, name="stale", local_path="/tmp/stale")
        old = _static_findings()[:2]
        link_performance_findings(old)
        await crud.save_health_findings(session, stale.id, old)
        await crud.finalize_performance_opportunities(session, stale.id, analyzed_commit="b" * 40)
        await session.execute(
            update(PerformanceSummary)
            .where(PerformanceSummary.repository_id == stale.id)
            .values(performance_model_version=PERFORMANCE_MODEL_VERSION - 1)
        )
        # A cause an older model wrote and a later run resolved: still served by
        # id, from a details blob with none of today's keys, and a stored
        # strategy whose safety was never written.
        resolved = (
            (
                await session.execute(
                    select(PerformanceOpportunity).where(
                        PerformanceOpportunity.repository_id == stale.id
                    )
                )
            )
            .scalars()
            .first()
        )
        resolved.status = "resolved"
        resolved.performance_model_version = PERFORMANCE_MODEL_VERSION - 1
        resolved.details_json = "{}"
        resolved.fix_strategy = resolved.fix_strategy or "batch_or_prefetch_io"
        resolved.fix_safety = None

        empty = await insert_repo(session, name="empty", local_path="/tmp/empty")
        await session.commit()
    return {
        "full": full.id,
        "stale": stale.id,
        "empty": empty.id,
        "resolved": resolved.opportunity_id,
    }


def _untyped_twin(app: FastAPI) -> FastAPI:
    """The same three endpoints, mounted with no response model: what they served before."""
    twin = FastAPI()
    twin.state.session_factory = app.state.session_factory
    twin.dependency_overrides = app.dependency_overrides
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith(_PREFIX):
            twin.add_api_route(route.path, route.endpoint, methods=["GET"])
    return twin


async def _requests(client: AsyncClient, repos: dict[str, str]) -> list[tuple[str, dict]]:
    full = _PREFIX.format(repo_id=repos["full"])
    out: list[tuple[str, dict]] = [
        (full, {}),
        (full, _EVERYTHING),
        (full, {**_EVERYTHING, "view": "summary"}),
        (full, {**_EVERYTHING, "include_unverified": "true"}),
        (full, {"context": "test", "actionability": "investigate"}),
        (full, {"context": "nowhere", "sort": "nope", "proof": "maybe"}),
        (full, {**_EVERYTHING, "area": "src", "area_depth": 1}),
        (full, {**_EVERYTHING, "file_paths": "src/a.py,src/b.py"}),
        (full, {**_EVERYTHING, "sort": "leverage", "limit": 1, "offset": 1}),
        (full, {**_EVERYTHING, "queue": "true", "static_cost": "grows_with_data"}),
    ]
    listed = (await client.get(full, params={**_EVERYTHING, "include_unverified": "true"})).json()
    for item in listed["items"]:
        one = f"{full}/{item['opportunity_id']}"
        out += [
            (one, {}),
            (one, {"evidence_limit": 1}),
            (one, {"evidence_limit": 1, "evidence_offset": 1}),
            (f"{one}/findings", {}),
            (f"{one}/findings", {"limit": 1}),
        ]
    out += [
        (f"{full}/perf_0123456789abcdef0123", {}),
        (f"{full}/not-an-id", {}),
        (f"{full}/not-an-id/findings", {}),
    ]
    resolved = f"{_PREFIX.format(repo_id=repos['stale'])}/{repos['resolved']}"
    out += [(resolved, {}), (f"{resolved}/findings", {})]
    for name in ("stale", "empty"):
        page = _PREFIX.format(repo_id=repos[name])
        out += [(page, {}), (page, _EVERYTHING)]
    return out


async def _bodies(app: FastAPI, client: AsyncClient) -> list[tuple[str, dict, bytes, bytes]]:
    repos = await _seed(app)
    twin = _untyped_twin(app)
    out = []
    async with AsyncClient(transport=ASGITransport(app=twin), base_url="http://test") as before:
        for url, params in await _requests(client, repos):
            typed = await client.get(url, params=params)
            untyped = await before.get(url, params=params)
            assert typed.status_code == untyped.status_code == 200, (url, params, typed.text)
            out.append((url, params, typed.content, untyped.content))
    return out


async def test_every_route_serves_the_bytes_it_served_without_a_model(
    app, client: AsyncClient
) -> None:
    for url, params, typed, untyped in await _bodies(app, client):
        assert typed == untyped, (url, params)


#: Declared fields a route never sends, and why.
_NEVER_SENT = {
    # Shared with the queue row; only a list reads the runtime evidence workloads.
    "PerformanceOpportunityDetail.runtime_evidence",
}


def _adapter(url: str) -> TypeAdapter:
    if url.endswith("/findings"):
        return TypeAdapter(wire.PerformanceOpportunityFindingsPage)
    if url.endswith("performance-opportunities"):
        return TypeAdapter(wire.PerformanceOpportunityPage)
    return TypeAdapter(wire.PerformanceOpportunityDetailResponse)


def _walk(value: Any, seen: dict[type, set[str]], extras: set[str]) -> None:
    if isinstance(value, BaseModel):
        cls = type(value)
        seen.setdefault(cls, set()).update(value.model_fields_set)
        extras.update(f"{cls.__name__}.{key}" for key in value.model_extra or {})
        for name in value.model_fields_set:
            _walk(getattr(value, name), seen, extras)
    elif isinstance(value, dict):
        for item in value.values():
            _walk(item, seen, extras)
    elif isinstance(value, list):
        for item in value:
            _walk(item, seen, extras)


async def test_the_models_name_every_key_and_the_store_reaches_every_field(
    app, client: AsyncClient
) -> None:
    seen: dict[type, set[str]] = {}
    extras: set[str] = set()
    for url, _params, typed, _untyped in await _bodies(app, client):
        _walk(_adapter(url).validate_json(typed), seen, extras)

    assert not extras, f"keys the models do not declare: {sorted(extras)}"
    unseen = {
        f"{cls.__name__}.{name}"
        for cls, names in seen.items()
        for name in cls.model_fields
        if name not in names
    } - _NEVER_SENT
    assert not unseen, f"declared fields no response carried: {sorted(unseen)}"
    assert {cls.__name__ for cls in seen} >= {
        name for name in wire.__all__ if name != "PerformanceOpportunityDetailResponse"
    }


def test_the_engines_measured_hotspot_evidence_fits_the_wire_model() -> None:
    """No static finding backs a measured hotspot, so the engine's row has no id."""
    (row,) = _measured_hotspot("src/svc.py::load", "w-r1", 1).evidence
    assert row["finding_id"] is None
    assert wire.PerformanceOpportunityEvidence.model_validate(row).finding_id is None


async def test_a_measured_hotspot_with_no_finding_id_serializes_through_the_routes(
    app, client: AsyncClient
) -> None:
    repos = await _seed(app)
    full = _PREFIX.format(repo_id=repos["full"])
    listed = (await client.get(full, params=_EVERYTHING)).json()
    measured = [i for i in listed["items"] if i["biomarker_type"] == MEASURED_HOTSPOT]
    assert measured
    one = f"{full}/{measured[0]['opportunity_id']}"
    detail = await client.get(one)
    findings = await client.get(f"{one}/findings")
    assert detail.status_code == findings.status_code == 200, (detail.text, findings.text)
    assert [row["finding_id"] for row in detail.json()["evidence"]] == [None]
    assert [row["finding_id"] for row in findings.json()["items"]] == [None]
