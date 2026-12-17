"""A public host no config maps reads as the workspace repo whose routes its calls hit."""

from __future__ import annotations

from repowise.core.workspace.contracts import Contract
from repowise.core.workspace.matching import annotate_consumer_targets, run_matching
from repowise.core.workspace.matching.http import VIA_ROUTE_OVERLAP
from repowise.core.workspace.origins import LinkStrategy

_API = [
    "http::GET::/api/user",
    "http::POST::/api/users/login",
    "http::GET::/api/articles/{param}",
    "http::PUT::/api/articles/{param}",
]


def _c(repo: str, role: str, contract_id: str, **meta) -> Contract:
    return Contract(
        repo=repo,
        contract_id=contract_id,
        contract_type="http",
        role=role,
        file_path=f"{role}.ts",
        symbol_name="x",
        confidence=0.9,
        meta=dict(meta),
    )


def _calls(ids: list[str], host: str = "api.acme.example") -> list[Contract]:
    return [_c("web", "consumer", i, host=host) for i in ids]


def test_a_host_whose_calls_are_one_repos_routes_is_that_repo() -> None:
    providers = [_c("api", "provider", i) for i in _API]
    calls = _calls([*_API[:3], "http::GET::/api/articles/{param}", "http::GET::/api/tags"])
    contracts = [*providers, *calls]

    annotate_consumer_targets(contracts)
    links = run_matching(contracts).links

    assert all(c.meta.get("target_repo") == "api" for c in calls)
    assert all(c.meta.get("target_via") == VIA_ROUTE_OVERLAP for c in calls)
    assert "external" not in calls[0].meta
    assert {lk.strategy for lk in links} == {LinkStrategy.SERVICE_MAPPED}
    # /api/tags has no route, so no route link
    assert {lk.contract_id for lk in links} == set(_API[:3])


def test_a_host_sharing_two_routes_stays_third_party() -> None:
    providers = [_c("api", "provider", i) for i in _API]
    calls = _calls(["http::GET::/api/user", "http::POST::/api/users/login"])
    contracts = [*providers, *calls]

    annotate_consumer_targets(contracts)

    assert all(c.meta.get("external") is True for c in calls)
    assert run_matching(contracts).links == []


def test_a_host_matching_under_half_its_calls_stays_third_party() -> None:
    providers = [_c("api", "provider", i) for i in _API]
    other = [f"http::GET::/v1/charges/{n}" for n in range(5)]
    calls = _calls([*_API[:3], *other])

    annotate_consumer_targets([*providers, *calls])

    assert all(c.meta.get("external") is True for c in calls)


def test_two_repos_serving_as_many_routes_place_the_host_in_neither() -> None:
    providers = [_c(repo, "provider", i) for repo in ("api-a", "api-b") for i in _API]
    calls = _calls(_API)

    annotate_consumer_targets([*providers, *calls])

    assert all(c.meta.get("external") is True for c in calls)


def test_a_mapped_host_is_left_to_its_mapping() -> None:
    providers = [_c(repo, "provider", i) for repo in ("api", "legacy") for i in _API]
    calls = _calls(_API)

    annotate_consumer_targets([*providers, *calls], {"api.acme.example": "legacy"})

    assert {c.meta.get("target_repo") for c in calls} == {"legacy"}


def test_operational_paths_and_catch_alls_are_no_evidence() -> None:
    providers = [
        _c("api", "provider", i)
        for i in ("http::GET::/{param}", "http::GET::/health", "http::GET::/status", "http::GET::/api/{param}")
    ]
    calls = _calls(
        ["http::GET::/health", "http::GET::/status", "http::GET::/customers", "http::GET::/api/charges"],
        host="api.stripe.com",
    )

    annotate_consumer_targets([*providers, *calls])

    assert all(c.meta.get("external") is True for c in calls)


def test_a_call_on_a_base_variable_is_not_placed_by_its_host() -> None:
    providers = [_c("api", "provider", i) for i in _API]
    calls = [_c("web", "consumer", i, host="api.acme.example", base_token="API") for i in _API]

    annotate_consumer_targets([*providers, *calls])

    assert not any(c.meta.get("target_via") == VIA_ROUTE_OVERLAP for c in calls)


def test_calls_reaching_one_templated_route_are_one_route_of_evidence() -> None:
    providers = [_c("api", "provider", "http::GET::/items/{param}")]
    calls = _calls([f"http::GET::/items/{n}" for n in ("a", "b", "c")], host="api.vendor.example")

    annotate_consumer_targets([*providers, *calls])

    assert all(c.meta.get("external") is True for c in calls)


def test_operational_calls_still_count_toward_the_half() -> None:
    providers = [_c("api", "provider", i) for i in _API]
    ops = [f"http::GET::/{word}" for word in ("health", "status", "metrics", "ping")]
    calls = _calls([*_API[:3], *ops])

    annotate_consumer_targets([*providers, *calls])

    assert all(c.meta.get("external") is True for c in calls)


def test_a_mount_or_version_prefix_on_one_side_still_meets_the_route() -> None:
    providers = [_c("api", "provider", i.replace("/api/", "/")) for i in _API]
    calls = _calls([i.replace("/api/", "/api/v1/") for i in _API])

    annotate_consumer_targets([*providers, *calls])

    assert {c.meta.get("target_repo") for c in calls} == {"api"}
