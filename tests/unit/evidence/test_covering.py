"""``evidence.covering``: the function that holds a run's time through one shared helper."""

from __future__ import annotations

from repowise.core.evidence.covering import (
    DRIVES,
    HOLDS_PART,
    CostRow,
    covering_callers,
    driven_share,
    part_under,
)
from repowise.core.evidence.verdict import (
    ACT,
    COVERED,
    EXPECTED,
    INVESTIGATE,
    WAITS,
    Verdict,
    covered_by,
)

P = "src/cli/persist.py"
H = "src/cli/console.py::run_async"
BODY = 200


def _row(name: str, inclusive: float, self_share: float = 0.0, drivers=()) -> CostRow:
    sid = name if "::" in name else f"{P}::{name}"
    return CostRow(
        sid,
        inclusive,
        self_share,
        (),
        tuple({"symbol": d if "::" in d else f"{P}::{d}", "share": s} for d, s in drivers),
    )


def _health() -> list[CostRow]:
    """The L3 ``repowise health`` shape: ``load_queue`` holds 77% of the run
    through ``run_async``, which other loaders call too, under a table renderer
    that the CLI framework calls."""
    return [
        CostRow(f"{P}::render", 0.79, 0.0, (), ({"name": "click.invoke", "share": 1.0},)),
        _row("load_queue", 0.77, 0.0002, [("render", 1.0)]),
        _row(H, 0.88, 0.0, [("load_queue", 0.86), ("load_report", 0.13)]),
        _row("load_report", 0.11, 0.0, [("render", 1.0)]),
        _row("leaf", 0.10, 0.10, [("load_queue", 1.0)]),
    ]


def _bodies(rows) -> dict[str, int]:
    return {r.symbol_id: BODY for r in rows}


def _found(rows, *, ranked=(), bodies=None, eligible=None):
    return covering_callers(
        rows,
        eligible=eligible if eligible is not None else {r.symbol_id for r in rows},
        ranked=set(ranked),
        bodies=bodies if bodies is not None else _bodies(rows),
    )


def test_a_caller_holding_the_run_through_a_shared_helper_is_named() -> None:
    (held,) = _found(_health())
    assert held.symbol_id == f"{P}::load_queue"
    assert held.through == H
    assert held.as_dict() == {
        "symbol_id": f"{P}::load_queue",
        "share": 0.77,
        "through": H,
        "reason": "holds 77% of the run, 0% in its own code and 98% through run_async, a helper "
        "other callers share: act here before the rows under it, then measure the run again",
    }


def test_an_entry_the_framework_calls_is_never_named() -> None:
    """``render`` holds the run through ``load_queue``; were ``load_queue``
    shared, ``render`` would still be the CLI framework's entry."""
    rows = [
        CostRow(f"{P}::main", 0.6, 0.0, (), ({"name": "click.invoke", "share": 1.0},)),
        _row(H, 0.7, 0.0, [("main", 0.85), ("other", 0.15)]),
        _row("other", 0.1, 0.0, [("x", 1.0)]),
    ]
    assert _found(rows) == []


def test_a_dispatcher_whose_time_is_spread_is_never_named() -> None:
    rows = [
        _row("dispatch", 0.6, 0.0, [("top", 1.0)]),
        _row("a", 0.3, 0.0, [("dispatch", 1.0)]),
        _row("b", 0.3, 0.0, [("dispatch", 1.0)]),
        _row(H, 0.35, 0.0, [("a", 0.5), ("b", 0.5)]),
    ]
    assert [c.symbol_id for c in _found(rows)] == []


def test_a_child_that_is_the_callers_alone_is_the_same_path() -> None:
    """``load_queue`` drives all of its helper: the helper is its own next
    link, not a shared mechanism, so neither is named."""
    rows = [
        _row("load_queue", 0.5, 0.0, [("render", 1.0)]),
        _row("build", 0.5, 0.45, [("load_queue", 1.0)]),
    ]
    assert _found(rows) == []


def test_a_wrapper_or_a_function_with_no_known_body_is_never_named() -> None:
    rows = _health()
    assert _found(rows, bodies={**_bodies(rows), f"{P}::load_queue": 35}) == []
    assert _found(rows, bodies={}) == []


def test_guards_on_share_self_rank_and_eligibility() -> None:
    rows = _health()
    queue = f"{P}::load_queue"
    assert _found(rows, ranked={queue}) == []
    assert _found(rows, eligible={r.symbol_id for r in rows} - {queue}) == []
    # Nearly the whole run is the workload itself.
    whole = [
        r if r.symbol_id != queue else _row("load_queue", 0.92, 0.0, [("render", 1.0)])
        for r in rows
    ]
    assert _found(whole) == []
    # Under the share floor, and a caller whose own code holds its time.
    small = [
        r if r.symbol_id != queue else _row("load_queue", 0.15, 0.0, [("render", 1.0)])
        for r in rows
    ]
    assert _found(small) == []
    busy = [
        r if r.symbol_id != queue else _row("load_queue", 0.77, 0.4, [("render", 1.0)])
        for r in rows
    ]
    assert _found(busy) == []


def test_a_runtime_driver_is_not_another_caller() -> None:
    """An async function resumed from the job queue is the same caller's work."""
    rows = [
        _row("try_render", 0.48, 0.0, [("render", 1.0)]),
        CostRow(
            f"{P}::view_render",
            0.6,
            0.48,
            (),
            (
                {"symbol": f"{P}::try_render", "share": 0.8},
                {"name": "processTicksAndRejections", "share": 0.2},
            ),
        ),
    ]
    assert _found(rows) == []


def test_the_outermost_of_two_on_one_path_is_kept() -> None:
    rows = [
        _row("outer", 0.6, 0.0, [("top", 1.0)]),
        _row("shared_a", 0.65, 0.0, [("outer", 0.85), ("z", 0.15)]),
        _row("inner", 0.5, 0.0, [("shared_a", 1.0)]),
        _row("shared_b", 0.55, 0.0, [("inner", 0.8), ("z", 0.2)]),
    ]
    assert [c.symbol_id for c in _found(rows)] == [f"{P}::outer"]


def test_ranked_function_rows_it_drives_are_covered_import_rows_are_not() -> None:
    rows = [
        *_health(),
        _row("deep", 0.05, 0.05, [("leaf", 0.95)]),
        _row("src/cli/queue.py::<module>", 0.02, 0.02, [("load_queue", 1.0)]),
        _row("other", 0.04, 0.04, [("load_report", 1.0)]),
    ]
    ranked = {f"{P}::leaf", f"{P}::deep", "src/cli/queue.py::<module>", f"{P}::other"}
    (held,) = _found(rows, ranked=ranked)
    assert held.covers == {f"{P}::leaf": 1.0, f"{P}::deep": 0.95}


def test_a_walk_through_a_driver_with_no_symbol_covers_nothing() -> None:
    rows = [*_health(), CostRow(f"{P}::nested", 0.05, 0.05, (), ({"name": "_do", "share": 1.0},))]
    (held,) = _found(rows, ranked={f"{P}::nested"})
    assert held.covers == {}


def test_covered_by_replaces_investigate_and_keeps_act_and_expected() -> None:
    (held,) = _found(
        [*_health(), _row("other", 0.05, 0.05, [("load_queue", 1.0)])],
        ranked={f"{P}::leaf", f"{P}::other"},
    )
    verdicts = {
        f"{P}::leaf": Verdict(INVESTIGATE, "no rule names what its time is"),
        f"{P}::other": Verdict(ACT),
        f"{P}::elsewhere": Verdict(EXPECTED, "the work"),
    }
    out = covered_by(verdicts, [held])
    assert out[f"{P}::leaf"] == Verdict(
        COVERED,
        "load_queue drives 100% of it and holds 77% of the run: act there first, then "
        "measure this again",
        f"{P}::load_queue",
    )
    assert out[f"{P}::other"] == verdicts[f"{P}::other"]
    assert out[f"{P}::elsewhere"] == verdicts[f"{P}::elsewhere"]
    assert covered_by(verdicts, []) == verdicts


def test_a_function_driving_itself_is_not_its_own_repo_caller() -> None:
    """Recursion is not a caller: an entry that calls itself is still an entry."""
    rows = [
        CostRow(
            f"{P}::walk",
            0.6,
            0.0,
            (),
            ({"symbol": f"{P}::walk", "share": 0.7}, {"name": "click.invoke", "share": 0.3}),
        ),
        _row(H, 0.7, 0.0, [("walk", 0.85), ("other", 0.15)]),
        _row("other", 0.1, 0.0, [("x", 1.0)]),
    ]
    assert _found(rows) == []


def test_waits_rows_are_covered_too() -> None:
    rows = [*_health(), _row("waiting", 0.05, 0.0, [("load_queue", 1.0)])]
    (held,) = _found(rows, ranked={f"{P}::waiting"})
    out = covered_by({f"{P}::waiting": Verdict(WAITS, "blocked")}, [held])
    assert out[f"{P}::waiting"].kind == COVERED


def test_a_partial_hop_above_the_first_never_claims_the_caller() -> None:
    """``mid`` takes 91% of its time from ``load_queue`` and the rest from
    another caller, which may have driven all of ``leaf2``: aggregate shares
    cannot say, so ``leaf2`` is not covered."""
    rows = [
        *_health(),
        _row("mid", 0.08, 0.0, [("load_queue", 0.91), ("load_report", 0.09)]),
        _row("leaf2", 0.011, 0.011, [("mid", 1.0)]),
        _row("leaf3", 0.02, 0.02, [("mid", 0.95)]),
    ]
    (held,) = _found(rows, ranked={f"{P}::leaf2", f"{P}::leaf3"})
    assert held.covers == {}


def _anitya() -> dict[str, CostRow]:
    """The r6 (anitya) shape: ``api_projects`` reaches its causes through a
    serializer two routes share, then two partial hops."""
    rows = [
        _row("api_projects", 0.43, 0.0, [("proxy", 1.0)]),
        _row("projects_v2", 0.07, 0.0, [("proxy", 1.0)]),
        _row("json", 0.49, 0.0, [("api_projects", 0.85), ("projects_v2", 0.13)]),
        _row("versions", 0.30, 0.0, [("json", 0.99)]),
        _row("stable", 0.20, 0.0, [("json", 0.93), ("packages", 0.07)]),
        _row("packages", 0.02, 0.0, [("proxy", 1.0)]),
        _row("sorted_versions", 0.50, 0.18, [("versions", 0.6), ("stable", 0.39)]),
        _row("get_plugins", 0.30, 0.30, [("sorted_versions", 1.0)]),
        _row("search", 0.05, 0.05, [("projects_search", 1.0)]),
    ]
    return {r.symbol_id: r for r in rows}


def test_driven_share_sums_every_path_up_to_the_caller() -> None:
    by_id = _anitya()
    caller = f"{P}::api_projects"
    plugins = driven_share(f"{P}::get_plugins", caller, by_id)
    assert plugins == driven_share(f"{P}::sorted_versions", caller, by_id)
    assert round(plugins, 3) == round(0.6 * 0.99 * 0.85 + 0.39 * 0.93 * 0.85, 3)
    assert plugins >= DRIVES
    # Another route's share of the same rows stays under the bar.
    assert driven_share(f"{P}::get_plugins", f"{P}::projects_v2", by_id) < DRIVES
    assert driven_share(caller, caller, by_id) == 1.0


def _listener() -> dict[str, CostRow]:
    """An ORM event listener every statement runs (Redash's ``after_execute``
    hook): each route's queries drive part of it, none most of it."""
    rows = [
        _row("dashboard", 0.26, 0.0, [("dispatch", 1.0)]),
        _row("alerts", 0.30, 0.25, [("dispatch", 1.0)]),
        _row("serialize_dashboard", 0.23, 0.03, [("dashboard", 0.99)]),
        _row("serialize_query", 0.09, 0.04, [("serialize_dashboard", 0.6), ("alerts", 0.4)]),
        _row("paginate", 0.17, 0.11, [("list", 1.0)]),
        _row("list", 0.20, 0.0, [("dispatch", 1.0)]),
        _row("after_execute", 0.25, 0.02,
             [("paginate", 0.22), ("serialize_query", 0.18), ("serialize_dashboard", 0.14)]),
        _row("table_names", 0.23, 0.23, [("after_execute", 1.0)]),
    ]
    return {r.symbol_id: r for r in rows}


def test_a_cost_every_request_runs_reads_under_a_caller_it_holds_a_part_of() -> None:
    by_id = _listener()
    row, dashboard = f"{P}::table_names", f"{P}::dashboard"
    driven = driven_share(row, dashboard, by_id)
    # 0.14 * 0.99 + 0.18 * 0.6 * 0.99 of the listener under the dashboard: under DRIVES.
    assert round(driven, 4) == round(0.14 * 0.99 + 0.18 * 0.6 * 0.99, 4) < DRIVES
    # Yet its self time there is a fifth of the dashboard handler's own time.
    assert round(part_under(row, dashboard, by_id, driven), 3) == round(driven * 0.23 / 0.26, 3)
    assert part_under(row, dashboard, by_id, driven) >= HOLDS_PART
    # Through alerts it is 0.18 * 0.4 of it, under a tenth of that handler's time.
    alerts = f"{P}::alerts"
    assert part_under(row, alerts, by_id, driven_share(row, alerts, by_id)) < HOLDS_PART
    # A caller or a row the read does not hold has no part.
    assert part_under(row, f"{P}::gone", by_id, 1.0) == 0.0
    assert part_under(f"{P}::gone", dashboard, by_id, 1.0) == 0.0


def test_driven_share_is_zero_off_the_callers_paths() -> None:
    by_id = _anitya()
    caller = f"{P}::api_projects"
    # Driven by a function the read did not hold: the path ends there.
    assert driven_share(f"{P}::search", caller, by_id) == 0.0
    assert driven_share(f"{P}::unknown", caller, by_id) == 0.0
    # A cycle ends the walk instead of looping.
    loop = {
        f"{P}::a": _row("a", 0.5, 0.0, [("b", 1.0)]),
        f"{P}::b": _row("b", 0.5, 0.0, [("a", 1.0)]),
    }
    assert driven_share(f"{P}::a", caller, loop) == 0.0


def test_driven_share_through_a_cycle_does_not_depend_on_the_order_it_is_walked() -> None:
    caller = f"{P}::handler"
    # a and b call each other; both are under the handler.
    rows = [
        _row("a", 0.5, 0.0, [("b", 0.5), ("handler", 0.5)]),
        _row("b", 0.5, 0.0, [("a", 0.5), ("handler", 0.5)]),
        _row("leaf", 0.4, 0.4, [("a", 0.5), ("b", 0.5)]),
    ]
    forward = {r.symbol_id: r for r in rows}
    backward = {r.symbol_id: r for r in reversed(rows)}
    flipped = {**forward, f"{P}::leaf": _row("leaf", 0.4, 0.4, [("b", 0.5), ("a", 0.5)])}
    got = {round(driven_share(f"{P}::leaf", caller, m), 6) for m in (forward, backward, flipped)}
    assert got == {0.75}


# ``driven by`` past callers that pass their time on.

Y = "hermes_yaml.py"


def _yaml_chain() -> dict[str, CostRow]:
    """Hermes: ``_load`` driven whole by ``safe_load`` (all its time is in
    ``_load``), driven by ``fast_safe_load`` (the same), driven by two
    manifest readers."""
    rows = [
        _row(f"{Y}::_load", 0.110, 0.10, [(f"{Y}::safe_load", 1.0)]),
        _row(f"{Y}::safe_load", 0.111, 0.0, [("files.py::fast_safe_load", 1.0)]),
        _row(
            "files.py::fast_safe_load",
            0.112,
            0.0,
            [("manifest.py::parse_manifest_file", 0.9), ("config.py::_platform_manifests", 0.1)],
        ),
        _row("manifest.py::parse_manifest_file", 0.5, 0.1, [("discovery.py::scan", 1.0)]),
    ]
    return {r.symbol_id: r for r in rows}


def test_driven_by_walks_past_callers_that_pass_their_time_on() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    by_id = _yaml_chain()
    # ``parse_manifest_file`` does more than call ``fast_safe_load``: the walk
    # stops there. Each share is the least it can be: the 2% of
    # ``fast_safe_load`` spent off the path could be either reader's.
    assert pass_through_drivers(f"{Y}::_load", by_id) == {
        f"{Y}::safe_load": {
            "drivers": {
                "manifest.py::parse_manifest_file": 0.8982,
                "config.py::_platform_manifests": 0.0836,
            },
            # The caller passed on the way is named, never hidden.
            "via": {
                "manifest.py::parse_manifest_file": ["files.py::fast_safe_load"],
                "config.py::_platform_manifests": ["files.py::fast_safe_load"],
            },
        }
    }
    # A caller with no cost row in the run ends the walk at its name.
    del by_id["files.py::fast_safe_load"]
    assert pass_through_drivers(f"{Y}::_load", by_id) == {
        f"{Y}::safe_load": {"drivers": {"files.py::fast_safe_load": 1.0}}
    }


def test_a_caller_whose_time_goes_elsewhere_too_is_not_walked_past() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    by_id = _yaml_chain()
    # ``safe_load`` spends a third of its time on something besides ``_load``:
    # its callers' shares are not ``_load``'s.
    by_id[f"{Y}::safe_load"] = _row(
        f"{Y}::safe_load", 0.165, 0.0, [("files.py::fast_safe_load", 1.0)]
    )
    assert pass_through_drivers(f"{Y}::_load", by_id) == {}
    assert pass_through_drivers("missing.py::f", by_id) == {}


def test_pass_through_drivers_stop_at_a_cycle_and_keep_the_heaviest() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    by_id = {
        "a.py::f": _row("a.py::f", 0.5, 0.4, [("a.py::w", 1.0)]),
        "a.py::w": _row(
            "a.py::w",
            0.5,
            0.0,
            [("a.py::f", 0.1), ("a.py::x", 0.5), ("a.py::y", 0.3), ("a.py::z", 0.1)],
        ),
    }
    assert pass_through_drivers("a.py::f", by_id, k=2) == {
        "a.py::w": {"drivers": {"a.py::x": 0.5, "a.py::y": 0.3}}
    }


def test_a_caller_driving_part_of_the_function_is_not_one_path_with_it() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    by_id = {
        "a.py::f": _row("a.py::f", 0.5, 0.4, [("a.py::w", 0.85), ("a.py::v", 0.15)]),
        "a.py::w": _row("a.py::w", 0.43, 0.0, [("a.py::x", 1.0)]),
        "a.py::v": _row("a.py::v", 0.08, 0.0, [("a.py::x", 1.0)]),
    }
    # ``w`` holds all of its time in ``f`` but drives only 85% of it.
    assert pass_through_drivers("a.py::f", by_id) == {}


def test_a_driver_of_the_callers_other_work_is_never_named() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    # Y -> w -> f takes 90 ticks, X -> w -> other takes 10, and another caller
    # drives f's last 10: X may have driven none of f, so it is not named, and
    # Y is named with the least it can have driven (80 of f's 100).
    by_id = {
        "a.py::f": _row("a.py::f", 100, 50, [("a.py::w", 0.9), ("a.py::v", 0.1)]),
        "a.py::w": _row("a.py::w", 100, 0, [("a.py::y", 0.9), ("a.py::x", 0.1)]),
    }
    assert pass_through_drivers("a.py::f", by_id) == {"a.py::w": {"drivers": {"a.py::y": 0.8}}}


def _paperless_chain(middleware_inside) -> dict[str, CostRow]:
    """paperless-ngx (F-HO-PL-5): ``annotate_document_count_by_ids`` under
    ``annotate_document_count_for_related_queryset`` under ``get_queryset``,
    which DRF's own ``list`` reaches from ``ApiVersionMiddleware`` and
    ``TagViewSet.list`` calls through ``super()``."""
    from dataclasses import replace

    q = "views.py::PermissionsAwareDocumentCountMixin::get_queryset"
    mw = "middleware.py::ApiVersionMiddleware::__call__"
    return {
        "permissions.py::annotate_document_count_by_ids": _row(
            "permissions.py::annotate_document_count_by_ids", 30.0, 25.0,
            [("permissions.py::annotate_document_count_for_related_queryset", 1.0)],
        ),
        "permissions.py::annotate_document_count_for_related_queryset": _row(
            "permissions.py::annotate_document_count_for_related_queryset", 31.0, 0.0, [(q, 1.0)]
        ),
        q: _row(q, 32.0, 0.0, [(mw, 0.66), ("views.py::TagViewSet::list", 0.31)]),
        mw: replace(_row(mw, 420.0, 30.0), inside=middleware_inside),
        "views.py::TagViewSet::list": _row("views.py::TagViewSet::list", 40.0, 0.0),
    }


def test_a_middleware_that_passes_requests_on_is_no_driver() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    chain = "convert_exception_to_response.<locals>.inner"
    by_id = _paperless_chain(({"name": chain, "kind": "library", "share": 1.0},))
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)

    # Only the view that asked for the queryset drives it; the middleware above
    # every request is the framework's chain, as a framework frame is.
    assert held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"] == {
        "views.py::TagViewSet::list": 0.264
    }


def test_a_middleware_that_calls_the_function_itself_still_drives_it() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    by_id = _paperless_chain(
        (
            {"name": "convert_exception_to_response.<locals>.inner", "kind": "library", "share": 0.9},
            {"name": "documents.views.PermissionsAwareDocumentCountMixin.get_queryset", "kind": "repo", "share": 0.1},
        )
    )
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)

    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )
    # A middleware whose own time is no request chain is a driver as before.
    by_id = _paperless_chain(({"name": "re.compile", "kind": "library", "share": 1.0},))
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)
    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )


def test_a_middleware_whose_callee_list_is_cut_still_drives() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    # Its callees on record hold 80% of its time: the function may be in the rest.
    by_id = _paperless_chain(
        ({"name": "convert_exception_to_response.<locals>.inner", "kind": "library", "share": 0.8},)
    )
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)
    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )


def test_a_driver_whose_time_is_a_repo_function_named_like_the_chain_still_drives() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    # ``jobs.Worker.dispatch`` is repo code, never the framework's request chain.
    by_id = _paperless_chain(({"name": "jobs.Worker.dispatch", "kind": "repo", "share": 1.0},))
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)
    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )


def test_a_middleware_whose_list_misses_a_few_percent_still_drives() -> None:
    from repowise.core.evidence.covering import pass_through_drivers

    # 4% of its time is in callees the stored list cut: a direct call may be there.
    by_id = _paperless_chain(
        (
            {"name": "convert_exception_to_response.<locals>.inner", "kind": "library", "share": 0.94},
            {"name": "re.compile", "kind": "library", "share": 0.02},
        )
    )
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)
    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )
    # A library's own ``dispatch`` is no request chain.
    by_id = _paperless_chain(({"name": "celery.dispatch", "kind": "library", "share": 1.0},))
    held = pass_through_drivers("permissions.py::annotate_document_count_by_ids", by_id)
    assert "middleware.py::ApiVersionMiddleware::__call__" in (
        held["permissions.py::annotate_document_count_for_related_queryset"]["drivers"]
    )


def test_driven_from_above_adds_the_least_share_through_each_caller() -> None:
    from repowise.core.evidence.covering import driven_from_above

    by_id = {
        "m.py::_stats": _row("m.py::_stats", 0.1, 0.0, [("m.py::user", 0.5), ("m.py::admin", 0.5)]),
        # ``user`` only calls ``_stats``; ``admin`` spends half its time elsewhere.
        "m.py::user": _row("m.py::user", 0.05, 0.0, [("r.py::record", 0.9), ("r.py::detail", 0.1)]),
        "m.py::admin": _row("m.py::admin", 0.1, 0.0, [("r.py::record", 0.8), ("m.py::user", 0.2)]),
    }
    # Through user all 90%: 0.045 of 0.1. Through admin at least 0.08 - 0.05 = 0.03
    # (each a hair lower: a stored share is taken at the least its rounding allows).
    assert driven_from_above("m.py::_stats", by_id, 0.0) == {
        "r.py::detail": 0.0499,
        "r.py::record": 0.7498,
    }
    # The row's own callers are never named above it; the floor drops the rest.
    assert driven_from_above("m.py::_stats", by_id, 0.5) == {"r.py::record": 0.7498}
    assert driven_from_above("missing.py::f", by_id, 0.0) == {}
    del by_id["m.py::user"]
    assert driven_from_above("m.py::_stats", by_id, 0.0) == {"r.py::record": 0.2999}
    # Stored shares are rounded: one that reads exactly half may be just under it.
    half = {
        "a.py::f": _row("a.py::f", 0.1, 0.0, [("a.py::u", 0.5), ("a.py::v", 0.5)]),
        "a.py::u": _row("a.py::u", 0.05, 0.0, [("a.py::top", 0.5)]),
        "a.py::v": _row("a.py::v", 0.05, 0.0, [("a.py::top", 0.5)]),
    }
    assert driven_from_above("a.py::f", half, 0.5) == {}


def test_drivers_through_names_only_a_caller_that_must_have_driven_the_row() -> None:
    from repowise.core.evidence.covering import drivers_through

    by_id = {
        "m.py::_stats": _row("m.py::_stats", 0.1),
        # ``record`` holds 0.3: 0.095 of it is ``_stats``, the rest other work.
        "r.py::record": _row("r.py::record", 0.3, 0.0, [("r.py::page", 0.6), ("r.py::job", 0.4)]),
    }
    # ``page``'s 0.18 may be all off the row: at least 0.18 - 0.205 is none of it.
    assert drivers_through("m.py::_stats", "r.py::record", 0.95, by_id, 0.5) == []
    by_id["r.py::record"] = _row("r.py::record", 0.1, 0.0, [("r.py::page", 1.0)])
    assert drivers_through("m.py::_stats", "r.py::record", 0.95, by_id, 0.5) == ["r.py::page"]
    assert drivers_through("m.py::_stats", "missing.py::f", 0.95, by_id, 0.5) == []
