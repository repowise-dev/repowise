"""When a run was measured, read from its own file: only an instant the tool records.

Recorded fixtures: ``pprof_go/cpu.pprof`` (Go, ``time_nanos`` set),
``evidence/pprof_rust/profile.pb.gz`` (pprof-rs, no ``time_nanos``),
``go_bench/test.json`` and ``bench.json`` (``go test -json``, go 1.26),
``evidence/pytest_benchmark.json`` (5.3.1), ``cpuprofile_js/app.cpuprofile``
(``startTime`` counts from boot), ``jfr_java/calc.jfr.txt`` (``startTime`` in
local time without a zone). ``PYTEST9_JUNIT`` is pytest 9.0.3's ``--junitxml``
output, recorded with the hostname replaced.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from repowise.core.evidence.add import prepare_evidence, prepare_evidence_files
from repowise.core.evidence.profile_formats import profile_formats
from repowise.core.evidence.profile_formats.model import epoch_time, wall_time

FIXTURES = Path(__file__).parents[2] / "fixtures"
SHA = "a" * 40

PYTEST9_JUNIT = (
    b'<?xml version="1.0" encoding="utf-8"?><testsuites name="pytest tests"><testsuite '
    b'name="pytest" errors="0" failures="0" skipped="0" tests="1" time="0.012" '
    b'timestamp="2026-12-05T20:31:17.404081+05:30" hostname="host"><testcase '
    b'classname="test_cart" name="test_adds" time="0.001" /></testsuite></testsuites>'
)


def _read(path: Path, **options) -> datetime | None:
    return prepare_evidence_files(
        [(path, path.read_bytes())], checkout_root=path.parent, commit=SHA, **options
    ).measured_at


def _run_time(fmt: str, data: bytes) -> datetime | None:
    reader = profile_formats.get(fmt).run_time
    assert reader is not None
    return reader(data)


def test_a_go_pprof_profile_is_dated_by_its_time_nanos() -> None:
    # Go writes when the profile started; the fixture was recorded on 2026-11-18.
    assert _read(FIXTURES / "pprof_go" / "cpu.pprof") == datetime(
        2026, 11, 18, 9, 32, 21, 291869, tzinfo=UTC
    )


def test_a_pprof_profile_without_time_nanos_has_no_date() -> None:
    profile = FIXTURES / "evidence" / "pprof_rust" / "profile.pb.gz"
    assert profile_formats.get("pprof").read(profile.read_bytes()).measured_at is None


def test_go_test_json_is_dated_by_its_first_event() -> None:
    go = FIXTURES / "go_bench"
    # test2json writes RFC 3339 with the zone: 01:09:33.8132603+05:30 is 19:39:33.813260 UTC.
    assert _run_time("go-test-json", (go / "test.json").read_bytes()) == datetime(
        2026, 11, 25, 19, 39, 33, 813260, tzinfo=UTC
    )
    assert _run_time("go-bench", (go / "bench.json").read_bytes()) == datetime(
        2026, 11, 19, 12, 14, 52, 319027, tzinfo=UTC
    )
    # Plain go test output records no time.
    assert _run_time("go-bench", (go / "bench.txt").read_bytes()) is None


def test_a_time_quoted_in_go_test_output_is_not_an_event_time() -> None:
    data = (
        b'{"Time":"2026-11-25T10:00:00Z","Action":"start","Package":"p"}\n'
        b'{"Time":"2026-11-25T10:00:01Z","Action":"output","Package":"p",'
        b'"Output":"{\\"Time\\":\\"2001-01-01T00:00:00Z\\"}\\n"}\n'
    )
    assert _run_time("go-test-json", data) == datetime(2026, 11, 25, 10, tzinfo=UTC)


def test_a_junit_suite_with_an_offset_is_dated_by_its_timestamp() -> None:
    assert _run_time("junit", PYTEST9_JUNIT) == datetime(
        2026, 12, 5, 15, 1, 17, 404081, tzinfo=UTC
    )


@pytest.mark.parametrize(
    "report",
    [
        # pytest before 8 and Ant: local time; jest-junit and Gradle: UTC. Neither says which.
        b'<testsuites><testsuite name="pytest" timestamp="2026-12-05T20:31:17.404081">'
        b'<testcase classname="t" name="a" time="1"/></testsuite></testsuites>',
        # Surefire writes no timestamp.
        b'<testsuite name="com.acme.CartTest" time="0.31" tests="1">'
        b'<testcase name="adds()" classname="com.acme.CartTest" time="0.3"/></testsuite>',
    ],
    ids=["no-offset", "none"],
)
def test_a_junit_suite_without_an_instant_has_no_date(report: bytes) -> None:
    assert _run_time("junit", report) is None


def test_combined_junit_reports_are_dated_by_the_earliest_suite() -> None:
    later = PYTEST9_JUNIT.replace(b"20:31:17.404081", b"20:45:00")
    files = [("a.xml", later), ("b.xml", PYTEST9_JUNIT)]
    prepared = prepare_evidence_files(files, checkout_root=None, commit=SHA)
    assert prepared.measured_at == datetime(2026, 12, 5, 15, 1, 17, 404081, tzinfo=UTC)


def test_pytest_benchmark_is_dated_by_its_datetime_in_utc() -> None:
    data = (FIXTURES / "evidence" / "pytest_benchmark.json").read_bytes()
    assert _run_time("pytest-benchmark", data) == datetime(
        2026, 11, 18, 9, 32, 26, 878748, tzinfo=UTC
    )
    # Before 5.0 it wrote datetime.utcnow() without an offset: still UTC.
    naive = data.replace(b"2026-11-18T09:32:26.878748+00:00", b"2026-11-18T09:32:26.878748")
    assert naive != data
    assert _run_time("pytest-benchmark", naive) == datetime(
        2026, 11, 18, 9, 32, 26, 878748, tzinfo=UTC
    )


@pytest.mark.parametrize(
    ("date", "expected"),
    [
        ("2026-11-19T10:00:00+02:00", datetime(2026, 11, 19, 8, tzinfo=UTC)),
        # Releases before 1.6 wrote local time without an offset.
        ("2019-04-01 12:00:00", None),
        (None, None),
    ],
)
def test_google_benchmark_is_dated_by_its_context_date_with_an_offset(date, expected) -> None:
    import json

    context = {"num_cpus": 8, **({"date": date} if date else {})}
    data = json.dumps({"context": context, "benchmarks": []}).encode()
    assert _run_time("google-benchmark", data) == expected


def test_a_pg_stat_statements_export_is_dated_by_its_capture() -> None:
    data = (
        b"captured_at,query,calls,total_time,rows\n"
        b"2026-11-26 09:00:00+00,select * from t where id = $1,4,10.0,4\n"
    )
    prepared = prepare_evidence(data, name="statements.csv", checkout_root=None)
    assert prepared.measured_at == datetime(2026, 11, 26, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    ("path", "options"),
    [
        # V8's startTime counts microseconds from boot, not from the epoch.
        (FIXTURES / "cpuprofile_js" / "app.cpuprofile", {}),
        # jfr print writes startTime in the printing machine's local time, without a zone.
        (FIXTURES / "jfr_java" / "calc.jfr.txt", {}),
        (FIXTURES / "speedscope_dotnet" / "trace.speedscope.json", {"value_kind": "cpu"}),
        (FIXTURES / "evidence" / "app.prof", {}),
        (FIXTURES / "evidence" / "hyperfine.json", {}),
        (FIXTURES / "evidence" / "vitest_bench.json", {}),
        (FIXTURES / "evidence" / "criterion" / "sort" / "32" / "new" / "estimates.json", {}),
        (FIXTURES / "evidence" / "benchmarkdotnet-report-full.json", {}),
        (FIXTURES / "evidence" / "jmh.json", {}),
    ],
    ids=[
        "cpuprofile", "jfr", "speedscope", "pstats", "hyperfine", "vitest", "criterion",
        "benchmarkdotnet", "jmh",
    ],
)
def test_a_format_that_records_no_instant_leaves_the_date_unknown(path: Path, options) -> None:
    assert _read(path, **options) is None


def test_merged_profiles_are_dated_by_the_earliest_and_only_when_every_one_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import repowise.core.evidence.add as add

    root = FIXTURES / "pprof_go"
    one = add.prepare_evidence(
        (root / "cpu.pprof").read_bytes(), name="cpu.pprof", checkout_root=root, commit=SHA
    )
    first = datetime(2026, 11, 18, 9, 0, tzinfo=UTC)
    times = {b"parent": one.measured_at, b"worker": first, b"untimed": None}
    monkeypatch.setattr(
        add, "prepare_evidence", lambda data, **_: replace(one, measured_at=times[data])
    )

    def merged(*names: bytes) -> datetime | None:
        files = [(name.decode(), name) for name in names]
        return add.prepare_evidence_files(files, checkout_root=root, commit=SHA).measured_at

    assert merged(b"parent", b"worker") == first
    assert merged(b"parent", b"untimed") is None


@pytest.mark.parametrize(
    ("value", "naive_is_utc", "expected"),
    [
        ("2026-11-18T09:32:26Z", False, datetime(2026, 11, 18, 9, 32, 26, tzinfo=UTC)),
        ("2026-11-18T09:32:26", False, None),
        ("2026-11-18T09:32:26", True, datetime(2026, 11, 18, 9, 32, 26, tzinfo=UTC)),
        ("1970-01-01T00:00:15Z", False, None),
        ("not a time", False, None),
        (17, False, None),
    ],
)
def test_wall_time_reads_only_an_instant(value, naive_is_utc, expected) -> None:
    assert wall_time(value, naive_is_utc=naive_is_utc) == expected


def test_epoch_time_refuses_a_zero_or_a_clock_from_boot() -> None:
    assert epoch_time(0) is None
    assert epoch_time(15_892_043_000) is None
    assert epoch_time(1_795_000_000 * 10**9) == datetime.fromtimestamp(1_795_000_000, UTC)


def test_a_time_a_benchmark_printed_is_not_an_event_time() -> None:
    printed = b'goos: linux\n{"Time":"2001-01-01T00:00:00Z"}\nBenchmarkX-8  10  5 ns/op\n'
    assert _run_time("go-bench", printed) is None


def test_a_suite_quoted_in_captured_output_is_not_read() -> None:
    quoted = PYTEST9_JUNIT.replace(
        b"</testsuite>",
        b'<system-out><![CDATA[<testsuite timestamp="2001-01-01T00:00:00Z">]]></system-out>'
        b"</testsuite>",
    )
    assert _run_time("junit", quoted) == datetime(2026, 12, 5, 15, 1, 17, 404081, tzinfo=UTC)


def test_a_time_far_past_now_is_no_runs() -> None:
    assert wall_time("2999-01-01T00:00:00Z") is None
    assert wall_time("9999-12-31T23:59:59-01:00") is None
    assert epoch_time(32_000_000_000 * 10**9) is None
