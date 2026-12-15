"""The evidence status view: freshness against the index, where the time went."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from repowise.cli.commands.evidence_cmd import _status_line
from repowise.core.evidence.status import (
    evidence_status,
    low_signal,
    run_note,
    run_share,
    run_status,
    split_words,
    unranked_note,
)


def _run(run_id: str, workload: str, commit: str | None, **fields) -> SimpleNamespace:
    base = {
        "id": run_id, "kind": "profile", "workload_name": workload,
        "workload_class": "entry_point", "environment": "local", "value_kind": "wall",
        "unit": "samples", "tool_name": None, "tool_version": None, "commit_sha": commit,
        "dirty": None, "ingested_at": datetime(2026, 1, 1, tzinfo=UTC), "measured_at": None,
        "units_total": None,
        "units_matched": None, "units_skipped": None, "units_outside_repo": None,
        "units_truncated": None, "skipped_json": None, "total_value": None,
        "explained_value": None, "repo_self_value": None, "wait_value": None,
        "library_value": None, "mapping_partial": False, "tests_failed": None,
        "total_samples": None,
    }
    return SimpleNamespace(**{**base, **fields})


def test_freshness_is_against_the_indexed_commit() -> None:
    head = "a" * 40
    status = evidence_status(
        [_run("r3", "build", head), _run("r2", "test", "b" * 40), _run("r1", "build", "c" * 40),
         _run("r0", "load", None)],
        head,
    )
    assert status["runs_stored"] == {"profile": 4}
    assert [(w["run_id"], w["freshness"]) for w in status["workloads"]] == [
        ("r3", "current"), ("r2", "stale"), ("r0", "unknown"),
    ]
    # Unknown values stay unknown.
    assert status["workloads"][0]["units"]["matched"] is None
    assert status["workloads"][0]["skipped"] is None


def test_a_run_share_needs_both_values() -> None:
    assert run_share(5300, 583) == 0.11
    assert run_share(None, 5) is None
    assert run_share(0, 0) is None
    assert run_share(10, 12) == 1.0


def test_the_split_leads_with_repo_code_and_is_unknown_without_it() -> None:
    shares = {"repo_self_share": 0.467, "wait_share": 0.3, "library_share": 0.116}
    assert split_words(shares) == "repo code itself 47%, waits 30%, libraries 12%"
    assert split_words({"repo_self_share": None, "wait_share": 0.3}) is None


def test_unknown_values_read_as_unknown_in_the_table() -> None:
    run = run_status(
        _run("r1", "[b]x[/b]", None, ingested_at=datetime(2026, 1, 1), total_value=10.0,
             explained_value=9.0, repo_self_value=5.0, wait_value=3.0, library_value=1.0,
             unit=None),
        None,
    )
    assert run["ingested_at"] == "2026-01-01T00:00:00+00:00"
    line = _status_line(run)
    assert "entry counts unknown" in line
    assert "repo code itself 50%, waits 30%, libraries 10% of 10." in line
    assert "explain" not in line
    older = _status_line(run_status(_run("r0", "old", None, total_value=10.0), None))
    assert "time split unknown." in older
    assert "None" not in line
    assert "\\[b]x\\[/b]" in line


def test_a_red_suites_failures_show_with_its_run() -> None:
    run = run_status(_run("r1", "python tests", "a" * 40, workload_class="unit_test", tests_failed=3), None)

    assert run["tests_failed"] == 3
    assert "; 3 tests failed." in _status_line(run)
    assert "tests failed" not in _status_line(run_status(_run("r2", "x", None, tests_failed=0), None))


def test_newest_is_by_measurement_time_like_the_ranking() -> None:
    # r2 was re-added later (newer ingest) but measured earlier than r1.
    status = evidence_status(
        [
            _run("r2", "build", None, ingested_at=datetime(2026, 3, 1, tzinfo=UTC),
                 measured_at=datetime(2026, 1, 1, tzinfo=UTC)),
            _run("r1", "build", None, ingested_at=datetime(2026, 2, 1, tzinfo=UTC),
                 measured_at=datetime(2026, 2, 1, tzinfo=UTC)),
            _run("b1", "build", None, kind="benchmark", measured_at=None),
        ],
        None,
    )
    assert [w["run_id"] for w in status["workloads"]] == ["r1", "b1"]
    assert status["runs_stored"] == {"benchmark": 1, "profile": 2}


def test_equal_measurement_times_pick_the_run_added_later() -> None:
    # Two different files measured at the same time: the later ingest is newest,
    # whichever id sorts higher.
    measured = datetime(2026, 1, 1, tzinfo=UTC)
    status = evidence_status(
        [
            _run("a-newer", "build", None, ingested_at=datetime(2026, 3, 1, tzinfo=UTC),
                 measured_at=measured),
            _run("z-older", "build", None, ingested_at=datetime(2026, 2, 1, tzinfo=UTC),
                 measured_at=measured),
        ],
        None,
    )
    assert [w["run_id"] for w in status["workloads"]] == ["a-newer"]


def test_a_partial_run_is_newest_only_without_a_complete_one() -> None:
    # Ranking skips partial runs, so status names the complete run it ranks.
    status = evidence_status(
        [
            _run("p2", "build", None, mapping_partial=True,
                 measured_at=datetime(2026, 3, 1, tzinfo=UTC)),
            _run("r1", "build", None, measured_at=datetime(2026, 2, 1, tzinfo=UTC)),
            _run("p1", "load", None, mapping_partial=True),
        ],
        None,
    )
    assert [w["run_id"] for w in status["workloads"]] == ["r1", "p1"]
    assert status["workloads"][1]["mapping_partial"] is True
    assert status["runs_stored"] == {"profile": 3}


def test_a_profile_without_sample_counts_is_flagged_with_its_cause() -> None:
    counted = _run("r1", "build", None, total_samples=4200, tool_name="pyinstrument")
    pruned = _run("r2", "build", None, tool_name="pyinstrument")
    uncounted = _run("r3", "build", None, tool_name="perf")
    timing = _run("r4", "pytest", None, kind="test_timing")

    assert [low_signal(r) for r in (counted, pruned, uncounted, timing)] == [
        None,
        "pruned_1pct",
        "no_samples",
        None,
    ]
    assert run_status(counted, None)["total_samples"] == 4200
    assert run_status(pruned, None)["low_signal"] == "pruned_1pct"
    assert "Low signal" in _status_line(run_status(pruned, None))
    assert "Low signal" not in _status_line(run_status(counted, None))


def _production(commit: str | None, **fields) -> SimpleNamespace:
    window = {
        "window_start": datetime(2026, 10, 30, 8, 0),  # SQLite hands it back without a zone
        "window_end": datetime(2026, 11, 26, 13, 29, tzinfo=UTC),
        "base_commit_sha": None,
    }
    return _run(
        "p1", "api", commit, kind="statement_stats", workload_class="production",
        environment="production", **{**window, **fields},
    )


def test_a_production_run_names_its_window_and_deploy() -> None:
    unknown = run_status(_production(None), None)
    assert unknown["window"] == {
        "start": "2026-10-30T08:00:00+00:00",
        "end": "2026-11-26T13:29:00+00:00",
        "base_commit": None,
        "claim": "in production over 2026-10-30 to 2026-11-26, deployed commit unknown",
    }
    assert unknown["window"]["claim"] in _status_line(unknown)

    span = run_status(
        _production(
            "b" * 40,
            window_start=datetime(2026, 11, 26, 13, 24, 55, tzinfo=UTC),
            base_commit_sha="a" * 40,
        ),
        None,
    )["window"]
    assert span["base_commit"] == "a" * 40
    assert span["claim"] == (
        f"in production over 2026-11-26 13:24 to 13:29 UTC, deployed {'a' * 12} to {'b' * 12}"
    )
    same = run_status(_production("b" * 40, base_commit_sha="b" * 40), None)["window"]
    assert same["claim"].endswith(f"deployed {'b' * 12}")
    oldest_only = run_status(_production(None, base_commit_sha="a" * 40), None)["window"]
    assert oldest_only["claim"].endswith(f"deployed from {'a' * 12}, newest commit unknown")
    unbounded = _production(None, window_start=None)
    assert run_status(unbounded, None)["window"]["claim"] == (
        "in production, window unknown, deployed commit unknown"
    )


def test_an_error_run_claims_each_samples_release_not_an_unknown_deploy() -> None:
    def error(commit: str | None) -> dict:
        run = _production(commit)
        run.kind = "error_event"
        return run_status(run, None)["window"]

    assert error(None)["claim"] == (
        "in production over 2026-10-30 to 2026-11-26, each sample read at the release it names"
    )
    assert error("b" * 40)["claim"].endswith(f"deployed {'b' * 12}")


def test_only_a_production_run_carries_a_window() -> None:
    for workload_class in ("entry_point", "load_test", "unit_test", "benchmark"):
        run = run_status(_run("r1", "w", "a" * 40, workload_class=workload_class), None)
        assert "window" not in run
        assert "in production" not in _status_line(run)


def test_a_run_repo_code_barely_explains_says_where_to_look_instead() -> None:
    # A database-bound run: waits lead, so the note names round-trips and queries.
    db = run_note({"repo_self_share": 0.0025, "wait_share": 0.7, "library_share": 0.2})
    assert db == (
        "faster code of its own moves this run little: waits hold 70%: fewer round-trips "
        "and queries, batched or cached, move it"
    )
    # A framework-bound run: libraries lead.
    lib = run_note({"repo_self_share": 0.057, "wait_share": 0.0, "library_share": 0.8})
    assert "libraries hold 80%: calling them less (caching, batching" in lib
    assert run_note(
        {"repo_self_share": 0.04, "wait_share": 0.5, "library_share": 0.1}, window_evidence=True
    ).endswith("(see the production statements and routes listed)")
    # Neither waits nor libraries hold much: no advice the split does not support.
    rest = run_note({"repo_self_share": 0.04, "wait_share": 0.01, "library_share": 0.02})
    assert "queries" not in rest and "outside repo code and its libraries" in rest
    assert rest.endswith("(start-up, imports, frames outside indexed code)")
    # A server run's threads idle between requests: idle threads may hold that time.
    server = run_note(
        {"repo_self_share": 0.01, "wait_share": 0.0, "library_share": 0.19,
         "workload_class": "load_test"}
    )
    assert server.endswith("(idle threads, start-up, imports, frames outside indexed code)")
    # At or over the bound, or with no split recorded: nothing to say.
    assert run_note({"repo_self_share": 0.10, "wait_share": 0.6, "library_share": 0.2}) is None
    assert run_note({"repo_self_share": None}) is None


def test_a_run_that_ranks_nothing_says_why() -> None:
    # Library-bound: no frame in repo code, so the split says where the time went.
    lib = _run("r1", "w", None, total_value=70.0, repo_self_value=0.0, wait_value=0.0,
               library_value=60.0, total_samples=7000)
    assert unranked_note(lib, top_samples=None, min_samples=30) == (
        "most time is outside repo code (repo code itself 0%, waits 0%, libraries 86%), so no "
        "function ranks. Libraries hold 86%: calling them less (caching, batching, fewer "
        "queries) moves it"
    )
    # Neither waits nor libraries hold the time: start-up, imports, unindexed frames.
    rest = _run("r1", "w", None, total_value=10.0, repo_self_value=0.1, wait_value=0.1,
                library_value=0.1, total_samples=1000)
    assert unranked_note(rest, top_samples=5, min_samples=30).endswith(
        "It is in start-up, imports and frames outside indexed code"
    )
    # Too short: repo code holds the time, but no function reached the floor.
    short = _run("r1", "w", None, total_value=1.77, repo_self_value=1.2, wait_value=0.0,
                 library_value=0.3, total_samples=177)
    assert unranked_note(short, top_samples=29, min_samples=30) == (
        "177 samples, too few to rank any function (the costliest holds 29, ranking needs "
        ">= 30): profile a longer run or repeat the workload"
    )
    # A function at the floor (stale, say, so unranked for another reason), a run with
    # no sample counts, or not a profile: no reason here, whatever the split.
    assert unranked_note(lib, top_samples=30, min_samples=30) is None
    assert unranked_note(short, top_samples=30, min_samples=30) is None
    assert unranked_note(_run("r1", "w", None, unit="s", total_value=1.0), top_samples=3,
                         min_samples=30) is None
    assert unranked_note(_run("r1", "w", None, kind="test_timing"), top_samples=1,
                         min_samples=30) is None


def test_a_run_that_sampled_no_repo_frame_says_to_profile_the_workers() -> None:
    """A gunicorn master profiled alone: every frame outside the checkout, so no
    repo code called the libraries and "calling them less" is no step."""
    master = _run("r1", "w", None, total_value=182.6, repo_self_value=0.0, wait_value=0.0,
                  library_value=182.6, total_samples=9131, units_total=57, units_matched=0,
                  units_outside_repo=57, skipped_json='{"outside_repo": 57}')
    note = unranked_note(master, top_samples=None, min_samples=30)
    assert note.startswith(
        "no sampled frame is in repo code (repo code itself 0%, waits 0%, libraries 100%), "
        "so no function ranks. It sampled a process that runs none of it"
    )
    assert "py-spy record --subprocesses" in note and "calling them less" not in note
    # A frame in the checkout that did not resolve, or one in generated code: it ran there.
    for skipped in ('{"outside_repo": 50, "generated": 7}', '{"outside_repo": 50, "unknown_symbol": 7}'):
        ran = _run("r1", "w", None, total_value=182.6, repo_self_value=0.0, wait_value=0.0,
                   library_value=182.6, total_samples=9131, units_matched=0, skipped_json=skipped)
        assert "calling them less" in unranked_note(ran, top_samples=None, min_samples=30)


def test_sampled_no_repo_code_reads_matched_and_skipped() -> None:
    from repowise.core.evidence.status import sampled_no_repo_code

    assert sampled_no_repo_code({"outside_repo": 57}, 0)
    assert not sampled_no_repo_code({"outside_repo": 57}, 3)
    assert not sampled_no_repo_code({"outside_repo": 57, "vendored": 1}, 0)
    assert not sampled_no_repo_code({}, 0)
    assert not sampled_no_repo_code({"outside_repo": 0}, None)


def test_a_workload_that_ranks_nothing_says_why_in_its_line() -> None:
    run = run_status(_run("r1", "w", "a" * 40, total_value=4.0, repo_self_value=0.0,
                          wait_value=0.0, library_value=4.0), "a" * 40)
    assert "Ranks no function" not in _status_line(run)
    run["unranked"] = "most time is outside repo code"
    assert _status_line(run).endswith(
        "\n  [yellow]Ranks no function: most time is outside repo code.[/yellow]"
    )
