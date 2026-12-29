"""Tests for the breaking-change guard — diff rules, impact, negatives, IO.

The negative cases (added optional field, widened set, brand-new endpoint) are
the load-bearing ones: the guard must stay silent on non-breaking changes.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from repowise.core.workspace.breaking_change import (
    SEVERITY_BREAKING,
    SEVERITY_WARNING,
    BreakingChangeReport,
    detect_breaking_changes,
    load_breaking_change_report,
    run_breaking_change_detection,
    save_breaking_change_report,
)
from repowise.core.workspace.contract_schema import ContractSchema, SchemaField
from repowise.core.workspace.contracts import Contract, ContractLink, ContractStore
from repowise.core.workspace.origins import LinkStrategy

# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _provider(cid, ctype="http", repo="api", file="src/handler.py", service=None, schema=None):
    return Contract(
        repo=repo,
        contract_id=cid,
        contract_type=ctype,
        role="provider",
        file_path=file,
        symbol_name="handler",
        confidence=0.9,
        service=service,
        schema=schema,
    )


def _link(cid, ctype="http", c_repo="web", c_file="src/client.ts", c_service=None, match="exact"):
    return ContractLink(
        contract_id=cid,
        contract_type=ctype,
        match_type=match,
        confidence=0.9,
        provider_repo="api",
        provider_file="src/handler.py",
        provider_symbol="handler",
        provider_service=None,
        consumer_repo=c_repo,
        consumer_file=c_file,
        consumer_symbol="call",
        consumer_service=c_service,
    )


def _store(contracts=None, links=None):
    return ContractStore(contracts=contracts or [], contract_links=links or [])


def _schema(request=None, response=None):
    return ContractSchema(
        source="proto", request_fields=request or [], response_fields=response or []
    )


def test_schema_diff_reports_uncertainty_until_source_declares_comparison_ready():
    before = ContractSchema(
        source="openapi",
        request_fields=[SchemaField("id", "string", required=True)],
        comparison_ready=False,
    )
    after = ContractSchema(source="openapi", comparison_ready=False)

    report = detect_breaking_changes(
        _store([_provider("http::POST::/orders", schema=before)]),
        _store([_provider("http::POST::/orders", schema=after)]),
    )

    assert _kinds(report) == ["schema_comparison_uncertain"]
    assert report.changes[0].severity == SEVERITY_WARNING


def test_schema_diff_reports_uncertainty_for_mismatched_comparison_fidelity():
    before = ContractSchema(
        source="openapi",
        comparison_key="openapi-wire-v1",
        request_fields=[SchemaField("id", "string", required=True)],
    )
    after = ContractSchema(source="openapi", comparison_key="openapi-wire-v2")

    report = detect_breaking_changes(
        _store([_provider("http::POST::/orders", schema=before)]),
        _store([_provider("http::POST::/orders", schema=after)]),
    )

    assert _kinds(report) == ["schema_comparison_uncertain"]
    assert report.changes[0].comparison_key == "openapi-wire-v2"


def _kinds(report):
    return sorted(c.kind for c in report.changes)


# ---------------------------------------------------------------------------
# Who serves a contract, and which repos can be compared
# ---------------------------------------------------------------------------


def _provided_link(cid, repo, ctype="http", service=None, c_repo="web"):
    return replace(_link(cid, ctype, c_repo=c_repo), provider_repo=repo, provider_service=service)


@pytest.mark.parametrize("order", [("orders", "front"), ("front", "orders")])
def test_a_removed_endpoint_is_reported_when_another_repo_serves_the_same_path(order):
    cid = "http::POST::/orders"
    previous = _store(
        [_provider(cid, repo=r) for r in order], [_provided_link(cid, "orders", c_repo="front")]
    )
    current = _store([_provider(cid, repo="front")], [_provided_link(cid, "front", c_repo="web")])

    [change] = detect_breaking_changes(previous, current).changes

    assert (change.kind, change.provider_repo) == ("removed_endpoint", "orders")
    # Its own caller, not whoever calls the other repo's copy.
    assert [ic.repo for ic in change.impacted_consumers] == ["front"]


def test_a_consumer_that_only_names_the_table_alike_is_marked():
    cid = "db::users"
    report = detect_breaking_changes(
        _store(
            [_provider(cid, ctype="db")],
            [
                replace(_link(cid, "db", c_repo="named"), strategy=LinkStrategy.SHARED_TABLE),
                replace(_link(cid, "db", c_repo="queries"), strategy=LinkStrategy.EXACT_ID),
                # One file that does both uses the table, whichever link comes first.
                replace(_link(cid, "db", c_repo="both"), strategy=LinkStrategy.SHARED_TABLE),
                replace(_link(cid, "db", c_repo="both"), strategy=LinkStrategy.EXACT_ID),
            ],
        ),
        _store(),
    )
    kept = BreakingChangeReport.from_dict(report.to_dict())
    assert {ic.repo: ic.same_name for ic in kept.changes[0].impacted_consumers} == {
        "named": True,
        "queries": False,
        "both": False,
    }


def test_each_repo_s_schema_is_compared_with_its_own():
    cid = "http::POST::/orders"
    wide = _schema(response=[SchemaField("id", "string"), SchemaField("sum", "string")])
    narrow = _schema(response=[SchemaField("id", "string")])
    a, b = _provider(cid, repo="a", schema=wide), _provider(cid, repo="b", schema=narrow)

    assert detect_breaking_changes(_store([b, a]), _store([a, b])).changes == []


def test_a_provider_whose_service_boundary_moved_was_not_removed():
    cid = "http::GET::/users"
    before = _store([_provider(cid, service=None)], [_link(cid)])
    after = _store([_provider(cid, service="src")], [_provided_link(cid, "api", service="src")])

    assert detect_breaking_changes(before, after).changes == []


def test_a_renamed_service_folder_removes_nothing():
    cid = "http::POST::/orders"
    before = _store([_provider(cid, file="svc/orders/a.py", service="svc/orders")])
    after = _store([_provider(cid, file="svc/order-api/a.py", service="svc/order-api")])

    assert detect_breaking_changes(before, after).changes == []


def test_a_route_moved_to_another_service_that_stays_beside_the_old_one_is_removed():
    cid = "http::POST::/orders"
    health = _provider("http::GET::/health", file="a/h.py", service="a")
    before = _store([health, _provider(cid, file="a/o.py", service="a")])
    after = _store([health, _provider(cid, file="b/o.py", service="b")])

    [change] = detect_breaking_changes(before, after).changes
    assert (change.contract_id, change.provider_service) == (cid, "a")


def test_two_services_merged_into_one_remove_nothing():
    cid = "http::GET::/health"
    files = {"a": "a/x.py", "b": "b/y.py"}
    before = _store([_provider(cid, file=f, service=s) for s, f in files.items()])
    after = _store([_provider(cid, file=f, service=None) for f in files.values()])

    assert detect_breaking_changes(before, after).changes == []


@pytest.mark.parametrize("ctype", ["topic", "data"])
def test_a_shared_topic_or_table_is_gone_only_when_nobody_declares_it(ctype):
    cid = f"{ctype}::orders"
    a, b = _provider(cid, ctype, repo="a"), _provider(cid, ctype, repo="b")

    assert detect_breaking_changes(_store([a, b]), _store([b])).changes == []
    assert _kinds(detect_breaking_changes(_store([a, b]), _store())) == ["removed_endpoint"] * 2


def test_a_manual_link_names_the_consumer_of_a_provider_in_a_service():
    cid = "http::GET::/users"
    manual = replace(_link(cid, match="manual"), provider_file="")

    [change] = detect_breaking_changes(
        _store([_provider(cid, service="svc")], [manual]), _store([], [manual])
    ).changes

    assert [ic.repo for ic in change.impacted_consumers] == ["web"]


def _read(store, **indexed):
    """*store* stamped as having read each repo, with (True) or without its wiki.db."""
    store.repo_provenance = {
        repo: {"head": "h", "indexed": "1" if ok else ""} for repo, ok in indexed.items()
    }
    return store


def test_a_repo_that_was_not_read_is_not_a_breaking_change(tmp_path, caplog):
    a, b = _provider("http::GET::/a", repo="a"), _provider("http::GET::/b", repo="b")
    previous = _read(_store([a, b]), a=True, b=True)

    # b lost its index, or its wiki.db could not be opened.
    for current in (_read(_store([a]), a=True), _read(_store([a]), a=True, b=False)):
        caplog.clear()
        report = run_breaking_change_detection(tmp_path, previous, current)
        assert report.changes == []
        assert "not compared for b" in caplog.text

    # A real removal in a repo that was read is still reported beside it.
    report = detect_breaking_changes(previous, _read(_store(), a=True))
    assert [c.provider_repo for c in report.changes] == ["a"]


def _read_by(version, head, contracts, links=None):
    store = _store(contracts, links)
    store.version = version
    store.repo_provenance = {"api": {"head": head}}
    return store


def test_a_new_format_at_the_same_commit_is_no_change():
    signature = _schema(request=[SchemaField("f", "", required=True)])
    before = _read_by(1, "a1", [_provider("http::GET::/a", schema=signature), _provider("topic::x")])
    after = _read_by(2, "a1", [_provider("http::GET::/a")])

    assert detect_breaking_changes(before, after).changes == []


def test_a_new_format_and_a_new_commit_still_reports_a_removed_route():
    signature = _schema(request=[SchemaField("f", "", required=True)])
    kept, gone = "http::GET::/a", "http::GET::/b"
    before = _read_by(
        1, "a1", [_provider(kept, schema=signature), _provider(gone)], [_link(gone)]
    )
    after = _read_by(2, "b2", [_provider(kept)])

    [change] = detect_breaking_changes(before, after).changes
    assert (change.kind, change.contract_id) == ("removed_endpoint", gone)
    assert [c.repo for c in change.impacted_consumers] == ["web"]


def test_a_new_format_and_an_uncommitted_change_still_reports_a_removed_route():
    before = _read_by(1, "a1", [_provider("http::GET::/a")])
    after = _read_by(2, "a1", [])
    after.repo_provenance["api"]["edited"] = "1"

    assert _kinds(detect_breaking_changes(before, after)) == ["removed_endpoint"]


def test_one_format_at_the_same_commit_is_compared():
    """An uncommitted edit moves the contracts, not HEAD."""
    before = _read_by(2, "a1", [_provider("http::GET::/a")])
    after = _read_by(2, "a1", [])

    assert _kinds(detect_breaking_changes(before, after)) == ["removed_endpoint"]


def test_a_baseline_without_provenance_is_compared_with_what_was_read():
    a, b = _provider("http::GET::/a", repo="a"), _provider("http::GET::/b", repo="b")

    report = detect_breaking_changes(_store([a, b]), _read(_store(), a=False))

    assert [c.provider_repo for c in report.changes] == ["a"]


def test_a_shared_topic_an_unread_repo_declared_is_not_gone():
    cid = "topic::orders"
    a, b = _provider(cid, "topic", repo="a"), _provider(cid, "topic", repo="b")

    report = detect_breaking_changes(_read(_store([a, b]), a=True, b=True), _read(_store(), a=True))

    assert report.changes == []


# ---------------------------------------------------------------------------
# Contract-level rule: removed endpoint
# ---------------------------------------------------------------------------


def test_removed_endpoint_with_consumer_is_breaking():
    prev = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    report = detect_breaking_changes(prev, _store())
    assert _kinds(report) == ["removed_endpoint"]
    change = report.changes[0]
    assert change.severity == SEVERITY_BREAKING
    assert change.contract_type == "http"
    assert [c.file for c in change.impacted_consumers] == ["src/client.ts"]
    assert change.impacted_consumers[0].node_id == "web"


def test_removed_endpoint_without_consumer_still_flags_but_no_impact():
    prev = _store([_provider("http::GET::/internal")])  # no links
    report = detect_breaking_changes(prev, _store())
    assert _kinds(report) == ["removed_endpoint"]
    assert report.changes[0].impacted_consumers == []


def test_added_endpoint_does_not_flag():
    curr = _store([_provider("http::GET::/new")], [_link("http::GET::/new")])
    report = detect_breaking_changes(_store(), curr)
    assert report.changes == []


def test_unchanged_endpoint_does_not_flag():
    store = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    # Distinct objects, same content.
    other = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    report = detect_breaking_changes(store, other)
    assert report.changes == []


def test_grpc_removed_method_is_breaking():
    prev = _store(
        [_provider("grpc::auth.AuthService/Login", ctype="grpc")],
        [_link("grpc::auth.AuthService/Login", ctype="grpc")],
    )
    report = detect_breaking_changes(prev, _store())
    assert _kinds(report) == ["removed_endpoint"]


# ---------------------------------------------------------------------------
# Field-level rules
# ---------------------------------------------------------------------------


def test_added_optional_field_does_not_flag():
    prev_s = _schema(request=[SchemaField("a", "string", number=1)])
    curr_s = _schema(
        request=[SchemaField("a", "string", number=1), SchemaField("b", "int32", number=2)]
    )
    prev = _store([_provider("grpc::S/M", "grpc", schema=prev_s)])
    curr = _store([_provider("grpc::S/M", "grpc", schema=curr_s)])
    report = detect_breaking_changes(prev, curr)
    assert report.changes == []


def test_added_required_field_is_breaking():
    prev_s = _schema(request=[SchemaField("a", "string", number=1)])
    curr_s = _schema(
        request=[
            SchemaField("a", "string", number=1),
            SchemaField("b", "int32", number=2, required=True),
        ]
    )
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    assert _kinds(report) == ["field_required"]
    assert report.changes[0].field_name == "b"
    assert report.changes[0].severity == SEVERITY_BREAKING


def test_optional_to_required_is_breaking():
    prev_s = _schema(request=[SchemaField("a", "string", number=1)])
    curr_s = _schema(request=[SchemaField("a", "string", number=1, required=True)])
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    assert _kinds(report) == ["field_required"]


def test_removed_response_field_is_breaking_request_field_is_warning():
    prev_s = _schema(
        request=[SchemaField("a", "string", number=1)],
        response=[SchemaField("r", "string", number=1)],
    )
    curr_s = _schema(request=[], response=[])
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    by_sev = {c.severity for c in report.changes}
    assert _kinds(report) == ["removed_field", "removed_field"]
    assert by_sev == {SEVERITY_BREAKING, SEVERITY_WARNING}


def test_field_type_change_is_breaking():
    prev_s = _schema(request=[SchemaField("a", "string", number=1)])
    curr_s = _schema(request=[SchemaField("a", "int64", number=1)])
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    assert _kinds(report) == ["field_type_changed"]
    assert report.changes[0].old_value == "string"
    assert report.changes[0].new_value == "int64"


def test_field_number_change_is_breaking():
    prev_s = _schema(request=[SchemaField("a", "string", number=1)])
    curr_s = _schema(request=[SchemaField("a", "string", number=7)])
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    assert _kinds(report) == ["field_number_changed"]


def test_no_schema_means_no_field_rules():
    # Both sides present but neither carries a schema → only contract-level rules.
    prev = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    curr = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    report = detect_breaking_changes(prev, curr)
    assert report.changes == []


# ---------------------------------------------------------------------------
# Impact resolution + rollups
# ---------------------------------------------------------------------------


def test_impact_resolves_service_node_id_from_consumer_service():
    prev = _store(
        [_provider("http::GET::/users")],
        [
            _link(
                "http::GET::/users", c_repo="web", c_file="apps/store/c.ts", c_service="apps/store"
            )
        ],
    )
    report = detect_breaking_changes(prev, _store())
    consumer = report.changes[0].impacted_consumers[0]
    assert consumer.node_id == "web::apps/store"
    assert consumer.service == "apps/store"


@pytest.mark.parametrize(
    ("ctype", "callers", "impacted"),
    [
        ("code", [(None, ["b", "a"])], ["a", "b"]),
        ("http", [("b", []), ("a", [])], ["b"]),
    ],
)
def test_each_function_of_a_file_that_calls_a_removed_export_is_a_consumer(
    ctype, callers, impacted
):
    cid = f"{ctype}::lib::Client.charge"
    links = [
        replace(_link(cid, ctype), consumer_symbol_id=f, consumer_symbol_ids=ids)
        for f, ids in callers
    ]
    report = detect_breaking_changes(_store([_provider(cid, ctype)], links), _store())
    assert [c.symbol_id for c in report.changes[0].impacted_consumers] == impacted


def test_report_rollups_count_breaking_and_impact():
    prev = _store(
        [_provider("http::GET::/a"), _provider("http::GET::/b")],
        [_link("http::GET::/a", c_repo="web"), _link("http::GET::/b", c_repo="mobile")],
    )
    report = detect_breaking_changes(prev, _store())
    d = report.to_dict()
    assert d["total"] == 2
    assert d["breaking_count"] == 2
    assert d["warning_count"] == 0
    assert d["impacted_repos"] == ["mobile", "web"]
    assert d["total_impacted_consumers"] == 2


def test_changes_sorted_breaking_before_warning():
    prev_s = _schema(
        request=[SchemaField("req", "string", number=1)],
        response=[SchemaField("res", "string", number=1)],
    )
    curr_s = _schema(request=[], response=[])  # removed both → 1 warning + 1 breaking
    report = detect_breaking_changes(
        _store([_provider("grpc::S/M", "grpc", schema=prev_s)]),
        _store([_provider("grpc::S/M", "grpc", schema=curr_s)]),
    )
    assert report.changes[0].severity == SEVERITY_BREAKING
    assert report.changes[-1].severity == SEVERITY_WARNING


def test_empty_stores_produce_empty_report():
    report = detect_breaking_changes(_store(), _store())
    assert not report.has_changes
    assert report.to_dict()["total"] == 0


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def test_report_round_trips_through_dict():
    prev = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    report = detect_breaking_changes(prev, _store(), generated_at="2026-06-19T00:00:00Z")
    restored = BreakingChangeReport.from_dict(report.to_dict())
    assert restored.generated_at == "2026-06-19T00:00:00Z"
    assert _kinds(restored) == _kinds(report)
    assert restored.changes[0].impacted_consumers[0].node_id == "web"
    assert restored.changes[0].provider_node_id == "api"


def test_comparison_evidence_round_trips_through_report() -> None:
    change = BreakingChangeReport.from_dict(
        {
            "changes": [
                {
                    "kind": "field_enum_changed",
                    "severity": "breaking",
                    "contract_id": "http::POST::/orders",
                    "contract_type": "http",
                    "provider_repo": "api",
                    "provider_file": "openapi.yaml",
                    "provider_symbol": "openapi:POST /orders",
                    "provider_service": None,
                    "detail": "request enum narrowed",
                    "side": "request",
                    "comparison_source": "openapi",
                    "comparison_key": "openapi-wire-v1",
                }
            ]
        }
    ).to_dict()["changes"][0]

    assert change["side"] == "request"
    assert change["comparison_source"] == "openapi"
    assert change["comparison_key"] == "openapi-wire-v1"


def test_save_and_load_report(tmp_path):
    prev = _store([_provider("http::GET::/users")], [_link("http::GET::/users")])
    run_breaking_change_detection(tmp_path, prev, _store())
    assert (tmp_path / ".repowise-workspace" / "breaking_changes.json").is_file()
    loaded = load_breaking_change_report(tmp_path)
    assert loaded is not None
    assert _kinds(loaded) == ["removed_endpoint"]


def test_load_missing_report_returns_none(tmp_path):
    assert load_breaking_change_report(tmp_path) is None


def test_save_returns_path(tmp_path):
    out = save_breaking_change_report(BreakingChangeReport(), tmp_path)
    assert out.name == "breaking_changes.json"


# ---------------------------------------------------------------------------
# Never-ran vs found-nothing
# ---------------------------------------------------------------------------


def test_detection_stamps_its_own_report():
    """Before this, run_breaking_change_detection never passed a timestamp, so
    every persisted report claimed to have never run."""
    report = detect_breaking_changes(ContractStore(), ContractStore())
    assert report.ran
    assert report.to_dict()["generated_at"]


def test_an_unbuilt_report_is_not_a_clean_one():
    report = BreakingChangeReport()
    assert not report.ran
    assert report.generated_at is None
    assert not report.has_changes
    assert report.to_dict()["generated_at"] is None


def test_legacy_empty_string_stamp_reads_as_never_ran():
    restored = BreakingChangeReport.from_dict({"generated_at": "", "changes": []})
    assert restored.generated_at is None
    assert not restored.ran


# ---------------------------------------------------------------------------
# Single repo: the (repo, service) filter
# ---------------------------------------------------------------------------


def _mono_store(*, route: bool, caller_service: str) -> ContractStore:
    """One repo: ``api`` serves GET /users, a caller in *caller_service* uses it."""
    cid = "http::GET::/users"
    contracts = [
        Contract("mono", cid, "http", "consumer", "web/a.ts", "call", 0.9, service=caller_service)
    ]
    links = []
    if route:
        contracts.append(Contract("mono", cid, "http", "provider", "api/app.py", "h", 0.9, "api"))
        links.append(
            ContractLink(
                cid, "http", "exact", 0.9,
                "mono", "api/app.py", "h", "api",
                "mono", "web/a.ts", "call", caller_service,
            )
        )  # fmt: skip
    return ContractStore(contracts=contracts, contract_links=links)


def test_mono_a_removed_route_breaks_a_caller_in_another_service() -> None:
    from repowise.core.workspace.repo_contracts import diff_repo_contracts

    change = diff_repo_contracts(
        _mono_store(route=True, caller_service="web"),
        _mono_store(route=False, caller_service="web"),
    )

    assert change.changed == 1
    [brk] = change.breaking
    assert (brk.provider_service, [ic.service for ic in brk.impacted_consumers]) == (
        "api",
        ["web"],
    )


def test_mono_a_removed_route_only_its_own_service_calls_breaks_no_other() -> None:
    from repowise.core.workspace.repo_contracts import diff_repo_contracts

    change = diff_repo_contracts(
        _mono_store(route=True, caller_service="api"),
        _mono_store(route=False, caller_service="api"),
    )

    assert (change.changed, change.breaking) == (1, [])


def _mono_link(cid: str, provider_service: str = "api") -> ContractLink:
    """web -> *provider_service*, both inside the repo ``mono``."""
    link = _link(cid, c_repo="mono", c_service="web")
    return replace(link, provider_repo="mono", provider_service=provider_service)


def test_mono_a_route_that_lost_two_response_fields_is_one_break() -> None:
    from repowise.core.workspace.repo_contracts import diff_repo_contracts

    cid = "http::GET::/users"
    fields = [SchemaField("id", "string"), SchemaField("name", "string")]
    before = _store(
        [_provider(cid, repo="mono", service="api", schema=_schema(response=fields))],
        [_mono_link(cid)],
    )
    after = _store(
        [_provider(cid, repo="mono", service="api", schema=_schema(response=[]))],
        [_mono_link(cid)],
    )

    change = diff_repo_contracts(before, after)

    assert (change.changed, len(change.breaking)) == (1, 1)


def test_mono_a_route_two_services_serve_breaks_when_one_drops_it() -> None:
    from repowise.core.workspace.repo_contracts import diff_repo_contracts

    cid = "http::GET::/users"

    def store(*services: str) -> ContractStore:
        providers = [_provider(cid, repo="mono", service=s) for s in services]
        return _store(providers, [_mono_link(cid, s) for s in services])

    # admin is listed last, so a shared-id index would keep it on both sides.
    change = diff_repo_contracts(store("api", "admin"), store("admin"))

    assert change.changed == 1
    [brk] = change.breaking
    assert (brk.kind, brk.provider_service) == ("removed_endpoint", "api")
    assert [ic.service for ic in brk.impacted_consumers] == ["web"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (None, "src/Orders.API"),
        ("examples/orders", None),
        ("src", "src/Orders.API"),
        ("src/Orders.API", "src/Orders.API/pyproject.toml"),
    ],
)
def test_a_route_whose_service_was_renamed_is_not_removed(
    before: str | None, after: str | None
) -> None:
    """The first update after services are read another way moves rows, not endpoints."""
    kept, dropped = "http::GET::/orders", "http::GET::/old"

    def store(service: str | None, *cids: str) -> ContractStore:
        return _store(
            [_provider(c, repo="mono", service=service) for c in cids],
            [_provided_link(c, "mono", service=service) for c in cids],
        )

    report = detect_breaking_changes(store(before, kept), store(after, kept))
    assert report.changes == []

    # A route that really went is still found, with who called it.
    [change] = detect_breaking_changes(store(before, kept, dropped), store(after, kept)).changes
    assert (change.kind, change.contract_id) == ("removed_endpoint", dropped)
    assert [ic.repo for ic in change.impacted_consumers] == ["web"]
