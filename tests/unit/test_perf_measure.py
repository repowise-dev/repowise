"""The timing rule: paired rounds with an A/A control, the unpaired fallback, baselines."""

from __future__ import annotations

import json
import math
import random
import sys
from itertools import permutations
from pathlib import Path

import pytest

from repowise.core.command_runner import CommandRun
from repowise.core.perf_measure import (
    BEFORE_AFTER_FLOOR,
    CONFIDENCE,
    EXTENDED_CONFIDENCE,
    INTERLEAVED_FLOOR,
    Baseline,
    BaselineError,
    CommandFailedError,
    Side,
    aa_band,
    baseline_path,
    collect,
    collect_rounds,
    compare,
    compare_paired,
    control_repeats,
    extend_rounds,
    load_baseline,
    machine_mismatch,
    machine_probe,
    machine_scope,
    placed_apart,
    round_orders,
    save_baseline,
    spawn_cost,
    split_noise,
    straddles,
    threshold,
    timings,
    too_cheap,
    unpaired_band,
)

# Ten runs with about 1% spread around 1.0 s, no drift between halves.
_STEADY = [1.00, 1.01, 0.99, 1.02, 0.98, 1.00, 1.01, 0.99, 1.02, 0.98]


def _scaled(factor: float, values: list[float] = _STEADY) -> list[float]:
    return [v * factor for v in values]


def _ok(seconds: float, cpu: float | None = None) -> CommandRun:
    return CommandRun(0, seconds, False, "", cpu)


def test_split_noise_compares_the_later_half_with_the_earlier_one() -> None:
    assert split_noise([1.0, 1.0, 1.1, 1.1]) == pytest.approx(0.1)
    # The middle run of an odd count sits in neither half.
    assert split_noise([1.0, 1.0, 9.0, 1.0, 1.0]) == 0.0
    assert split_noise([1.0]) == 0.0


def test_threshold_is_twice_the_noise_with_a_floor_per_mode() -> None:
    assert threshold("before_after", [0.0, 0.01]) == BEFORE_AFTER_FLOOR
    assert threshold("interleaved", [0.0, 0.005]) == INTERLEAVED_FLOOR
    assert threshold("before_after", [0.04, 0.01]) == pytest.approx(0.08)


@pytest.mark.parametrize(
    ("factor", "expected"),
    [(0.7, "faster"), (1.4, "slower"), (1.01, "noise"), (0.97, "noise")],
)
def test_unpaired_verdict_needs_the_whole_interval_past_the_threshold(
    factor: float, expected: str
) -> None:
    result = compare(Side(_STEADY), Side(_scaled(factor)))
    assert result.verdict == expected and not result.paired
    assert result.interval.low <= result.interval.estimate <= result.interval.high
    assert result.interval.estimate == pytest.approx(factor)


def test_a_noisy_machine_widens_the_unpaired_threshold_into_noise() -> None:
    # The later half of base runs is 20% slower than the earlier half: the
    # machine moved by itself, so a 30% change is not trusted.
    drifting = [1.0] * 5 + [1.2] * 5
    result = compare(Side(drifting), Side([v * 0.75 for v in drifting]))
    assert result.threshold == pytest.approx(0.4)
    assert result.verdict == "noise"


def test_the_unpaired_band_adds_the_machine_drift_to_the_split_half_lean() -> None:
    assert unpaired_band(1.0, [0.0, 0.01]) == BEFORE_AFTER_FLOOR
    assert unpaired_band(1.12, [0.03, 0.01]) == pytest.approx(0.15)
    assert unpaired_band(0.9, [0.02]) == pytest.approx(0.12)
    # A steady probe never narrows the band below twice the split-half noise.
    assert unpaired_band(1.0, [0.04]) == pytest.approx(0.08)


def test_a_steady_probe_keeps_the_protection_against_drift_it_cannot_see() -> None:
    # Head slowed 10% from something the probe does not share (a busy disk):
    # twice the split-half reads noise here, and so must the probe's band.
    base = _probed([1.0] * 5 + [1.04] * 5, 0.02)
    result = compare(base, _probed([1.10] * 10, 0.02))
    assert result.threshold == pytest.approx(0.08) and result.verdict == "noise"


def _probed(samples: list[float], probe: float) -> Side:
    return Side(samples, probe_samples=[probe] * len(samples))


def test_a_machine_that_slowed_between_sessions_reads_noise_not_slower() -> None:
    # Head ran 25% slower, and so did the probe: the machine moved, not the code.
    result = compare(_probed(_STEADY, 0.020), _probed(_scaled(1.25), 0.025))
    assert result.machine_drift == pytest.approx(1.25)
    assert result.threshold == pytest.approx(0.25 + split_noise(_STEADY))
    assert result.verdict == "noise"
    doc = result.to_json()
    assert doc["threshold_rule"] == "machine_drift"
    assert doc["machine_drift"] == {
        "base_probe_s": 0.020,
        "head_probe_s": 0.025,
        "ratio": pytest.approx(1.25),
    }
    # The same 25% with the probe steady is the code.
    steady = compare(_probed(_STEADY, 0.020), _probed(_scaled(1.25), 0.020))
    assert steady.threshold == BEFORE_AFTER_FLOOR and steady.verdict == "slower"


def test_without_probe_samples_the_unpaired_band_falls_back_to_twice_the_split_half() -> None:
    drifting = [1.0] * 5 + [1.04] * 5
    for base in (Side(drifting), _probed(drifting, 0.02)):
        result = compare(base, Side(_scaled(1.3, drifting)))
        assert result.machine_drift is None
        assert result.threshold == pytest.approx(2 * split_noise(drifting))
        doc = result.to_json()
        assert doc["threshold_rule"] == "split_noise" and doc["machine_drift"] is None


def _unpaired_session(
    rng: random.Random, factor: float, drift_sd: float, noise: float = 0.06
) -> Side:
    """One session: a machine state both the command and the probe see, then run noise."""
    machine = rng.gauss(0, drift_sd)
    samples = [factor * math.exp(machine + rng.gauss(0, noise)) for _ in range(10)]
    probes = [0.02 * math.exp(machine + rng.gauss(0, 0.045)) for _ in range(10)]
    return Side(samples, probe_samples=probes)


def _unpaired_verdicts(factor: float, drift_sd: float) -> list[str]:
    out = []
    for seed in range(200):
        rng = random.Random(90_000 + seed)
        base = _unpaired_session(rng, 1.0, drift_sd)
        out.append(compare(base, _unpaired_session(rng, factor, drift_sd)).verdict)
    return out


def test_unpaired_sessions_on_a_drifting_machine_give_almost_no_false_verdicts() -> None:
    # 200 simulated --save/--against pairs, the machine moving 11% (sd) between
    # sessions and 6% run noise: main's twice-the-split-half read about 1 in 4
    # of these faster or slower.
    unchanged = _unpaired_verdicts(1.0, 0.11)
    assert unchanged.count("faster") + unchanged.count("slower") <= 2
    # A 30% slowdown on a machine that drifts 3% between sessions.
    assert _unpaired_verdicts(1.3, 0.03).count("slower") >= 180


def test_machine_probe_times_a_fixed_loop() -> None:
    assert 0 < machine_probe(1_000) < machine_probe(200_000)


# --- paired rounds -----------------------------------------------------------


def test_each_pair_of_rounds_swaps_head_and_base() -> None:
    every = set(permutations(("base", "control", "head")))
    seen: set[tuple[str, ...]] = set()
    for seed in range(20):
        orders = round_orders(12, random.Random(seed))
        assert set(orders) <= every
        for first, second in zip(orders[::2], orders[1::2], strict=True):
            assert first.index("head") == second.index("base")
            assert first.index("base") == second.index("head")
            assert first.index("control") == second.index("control")
        seen.update(orders)
    assert seen == every
    assert len(round_orders(5, random.Random(0))) == 5


def test_collect_rounds_alternates_which_checkout_the_control_repeats(tmp_path: Path) -> None:
    base_dir, head_dir = tmp_path / "base", tmp_path / "head"
    calls: list[str] = []

    def runner(cwd: Path) -> CommandRun:
        calls.append(cwd.name)
        return _ok(2.0 if cwd == base_dir else 1.0)

    runs = collect_rounds(runner, base_dir, head_dir, rounds=4, warmup=1)
    assert [r.seconds for r in runs["control"]] == [2.0, 1.0, 2.0, 1.0]
    assert [r.seconds for r in runs["base"]] == [2.0] * 4
    assert [r.seconds for r in runs["head"]] == [1.0] * 4
    assert calls.count("base") == calls.count("head")


@pytest.mark.parametrize(
    "profile",
    [(1.0, 1.1, 1.21), (1.0, 1.1, 1.0)],
    ids=["each later slot slower", "middle slot slower"],
)
def test_a_slot_that_runs_slower_favours_neither_side(
    tmp_path: Path, profile: tuple[float, float, float]
) -> None:
    # Identical code; a slot of every round runs slower. A plain rotation put
    # head after base once and before it twice, and reversing a round's order
    # left the middle slot to the same run: either way the median leaned.
    calls = {"n": 0}

    def runner(_cwd: Path) -> CommandRun:
        calls["n"] += 1
        return _ok(profile[(calls["n"] - 3) % 3])  # after one warmup per side

    for seed in range(50):
        for rounds in (4, 10, 60):
            calls["n"] = 0
            runs = collect_rounds(
                runner,
                tmp_path / "base",
                tmp_path / "head",
                rounds=rounds,
                warmup=1,
                rng=random.Random(seed),
            )
            sides = {k: Side(timings(v)[0]) for k, v in runs.items()}
            result = compare_paired(sides["base"], sides["control"], sides["head"])
            assert result.verdict == "noise", (seed, rounds)


def test_extend_rounds_adds_pairs_up_to_the_cap_and_keeps_the_control_alternating(
    tmp_path: Path,
) -> None:
    base_dir, head_dir = tmp_path / "base", tmp_path / "head"

    def runner(cwd: Path) -> CommandRun:
        return _ok(2.0 if cwd == base_dir else 1.0)

    rng = random.Random(3)
    runs = collect_rounds(runner, base_dir, head_dir, rounds=5, warmup=1, rng=rng)
    runs = extend_rounds(runner, base_dir, head_dir, runs, rounds=10, rng=rng)
    # Pairs only: 5 -> 7 -> 9, and a tenth round would split a pair.
    assert len(runs["base"]) == len(runs["control"]) == len(runs["head"]) == 9
    # Round 5 is odd, so its control repeats head, as the round count goes on.
    expected = [2.0 if control_repeats(r) == "base" else 1.0 for r in range(9)]
    assert [r.seconds for r in runs["control"]] == expected


def test_extend_rounds_stops_when_its_time_budget_is_spent(tmp_path: Path) -> None:
    ticks = iter(range(0, 1000, 100))  # each look at the clock is 100 s later

    def runner(_cwd: Path) -> CommandRun:
        return _ok(1.0)

    rng = random.Random(0)
    runs = collect_rounds(runner, tmp_path / "b", tmp_path / "h", rounds=10, warmup=0, rng=rng)
    runs = extend_rounds(
        runner,
        tmp_path / "b",
        tmp_path / "h",
        runs,
        rounds=20,
        rng=rng,
        budget_s=250,
        clock=lambda: next(ticks),
    )
    # Started at 0; pairs begin at 100 and 200; at 300 the budget is spent.
    assert len(runs["base"]) == 14


def test_extend_rounds_starts_no_pair_that_would_not_fit_its_budget(tmp_path: Path) -> None:
    def runner(_cwd: Path) -> CommandRun:
        return _ok(100.0)  # a pair of three-run rounds takes 600 s

    rng = random.Random(0)
    runs = collect_rounds(runner, tmp_path / "b", tmp_path / "h", rounds=4, warmup=0, rng=rng)
    runs = extend_rounds(runner, tmp_path / "b", tmp_path / "h", runs, rounds=8, rng=rng)
    assert len(runs["base"]) == 4


def test_only_a_noise_whose_estimate_sits_past_the_band_straddles() -> None:
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(_STEADY, _STEADY, strict=True))
    ]
    clean = _paired(_STEADY, control, _STEADY)
    assert clean.verdict == "noise" and not straddles(clean)
    # Half the rounds 6% slower: the estimate (1.03) sits past the 2% band and the
    # interval (1 to 1.06) does not clear it.
    head = [b * (1.06 if r % 4 < 2 else 1.0) for r, b in enumerate(_STEADY)]
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(_STEADY, head, strict=True))
    ]
    edge = _paired(_STEADY, control, head)
    assert edge.verdict == "noise" and straddles(edge)
    slow = _paired(_STEADY, control, _scaled(1.5))
    assert slow.verdict == "slower" and not straddles(slow)
    assert not straddles(compare(Side(_STEADY), Side(head)))


def test_an_extended_result_holds_its_interval_to_the_stricter_confidence() -> None:
    base = _STEADY * 2
    head = _scaled(1.1, base)
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(base, head, strict=True))
    ]
    first = _paired(base, control, head, planned_rounds=20)
    grown = _paired(base, control, head, planned_rounds=10)
    assert first.interval.confidence == CONFIDENCE
    assert grown.interval.confidence == EXTENDED_CONFIDENCE
    assert grown.to_json()["rounds"] == {"used": 20, "planned": 10, "extended": True}
    assert first.to_json()["rounds"] == {"used": 20, "planned": 20, "extended": False}
    assert compare(Side(base), Side(head)).to_json()["rounds"] is None


def test_a_failing_control_run_names_its_round(tmp_path: Path) -> None:
    order = round_orders(1, random.Random(0))[0]
    results = iter(
        [CommandRun(3, 0.1, False, "") if side == "control" else _ok(1.0) for side in order]
    )
    with pytest.raises(CommandFailedError, match="control run 1 exited 3"):
        collect_rounds(
            lambda _cwd: next(results),
            tmp_path,
            tmp_path / "h",
            rounds=1,
            warmup=0,
            rng=random.Random(0),
        )


def _paired(base: list[float], control: list[float], head: list[float], **kw):
    return compare_paired(Side(base), Side(control), Side(head), **kw)


def test_a_checkout_that_warms_per_run_favours_neither_side(tmp_path: Path) -> None:
    # Identical code; each checkout gets 3% faster every time it runs (a cache it
    # fills). With the control always in base, base would run twice as often and
    # head would read slower.
    base_dir, head_dir = tmp_path / "base", tmp_path / "head"
    count = {base_dir: 0, head_dir: 0}

    def runner(cwd: Path) -> CommandRun:
        count[cwd] += 1
        return _ok(0.97 ** count[cwd])

    runs = collect_rounds(runner, base_dir, head_dir, rounds=10, warmup=1, rng=random.Random(1))
    sides = {k: Side(timings(v)[0]) for k, v in runs.items()}
    result = compare_paired(sides["base"], sides["control"], sides["head"])
    assert result.verdict == "noise"
    assert result.interval.estimate == pytest.approx(1.0, abs=0.05)


def test_paired_rounds_cancel_drift_that_swamps_unpaired_medians() -> None:
    # The machine slows 4% every round; head is 8% faster within every round.
    drift = [1.04**r for r in range(10)]
    base = [d * j for d, j in zip(drift, _STEADY, strict=True)]
    head = [d * j * 0.92 for d, j in zip(drift, _STEADY, strict=True)]
    control = [
        (b if control_repeats(r) == "base" else h) * 1.005
        for r, (b, h) in enumerate(zip(base, head, strict=True))
    ]
    paired = _paired(base, control, head)
    assert paired.verdict == "faster"
    assert paired.interval.estimate == pytest.approx(0.92)
    # The same runs unpaired: drift inflates each side's split-half noise and
    # the threshold swallows the change.
    assert compare(Side(base), Side(head)).verdict == "noise"


def test_the_aa_band_is_how_far_the_control_median_leans_from_one() -> None:
    assert aa_band([1.0] * 8) == INTERLEAVED_FLOOR
    # Wide but centred: the spread is the interval's business, not the band's.
    assert aa_band([0.80, 0.90, 0.97, 1.0, 1.0, 1.03, 1.10, 1.20]) == INTERLEAVED_FLOOR
    assert aa_band([1.02, 1.04, 1.05, 1.07, 1.09, 1.30]) == pytest.approx(0.06)


def test_a_noisy_but_centred_control_lets_a_clear_change_through() -> None:
    # Every run swings up to 20% either way; the head is 1.12x the base in every
    # round. Measured against the control ratios' spread, the change was noise.
    swing = [1.0, 0.8, 1.2, 0.85, 1.15, 1.0, 0.8, 1.2, 0.85, 1.15]
    base = [s * b for s, b in zip(swing, _STEADY, strict=True)]
    head = [b * 1.12 for b in base]
    control = [
        (b if control_repeats(r) == "base" else h) * swing[(r + 3) % 10]
        for r, (b, h) in enumerate(zip(base, head, strict=True))
    ]
    result = _paired(base, control, head)
    assert result.control_spread is not None and result.control_spread[0] <= 0.85
    assert result.threshold == INTERLEAVED_FLOOR
    assert result.verdict == "slower"


def test_a_change_inside_the_aa_band_is_noise() -> None:
    # The control swings 6% either way, so a steady 5% speedup is not called.
    head = _scaled(0.95)
    control = [
        (b if control_repeats(r) == "base" else h) * f
        for r, (b, h, f) in enumerate(
            zip(_STEADY, head, ([0.94, 0.94, 1.06, 1.06] * 3)[:10], strict=True)
        )
    ]
    result = _paired(_STEADY, control, head)
    assert result.threshold >= 0.06
    assert result.verdict == "noise"


def test_a_quiet_control_lets_a_small_steady_change_through() -> None:
    head = _scaled(0.96)
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(_STEADY, head, strict=True))
    ]
    result = _paired(_STEADY, control, head)
    assert result.threshold == INTERLEAVED_FLOOR
    assert result.verdict == "faster"
    assert result.spread == pytest.approx((0.96, 0.96))


def _simulate(factor: float, seed: int, noise: float = 0.05) -> str:
    rng = random.Random(seed)

    def run() -> float:
        return rng.lognormvariate(0, noise)

    base = [run() for _ in range(10)]
    head = [run() * factor for _ in range(10)]
    control = [run() * (1.0 if control_repeats(r) == "base" else factor) for r in range(10)]
    return _paired(base, control, head).verdict


def test_unchanged_code_reads_noise_and_a_thirty_percent_slowdown_reads_slower() -> None:
    # 5% lognormal run-to-run noise, 10 rounds, 200 simulated sessions each.
    unchanged = [_simulate(1.0, seed) for seed in range(200)]
    slowed = [_simulate(1.3, seed) for seed in range(200)]
    assert unchanged.count("noise") >= 190
    assert slowed.count("slower") >= 190


def test_too_cheap_is_checked_before_slower() -> None:
    assert too_cheap(0.03, 0.02) and not too_cheap(0.05, 0.02) and not too_cheap(0.001, None)
    result = _paired(_scaled(0.03), _scaled(0.03), _scaled(0.06), spawn_s=0.02)
    assert result.verdict == "too_cheap"
    doc = result.to_json()
    assert doc["too_cheap"] is True and doc["spawn_s"] == 0.02
    assert compare(Side(_scaled(0.03)), Side(_scaled(0.06)), spawn_s=0.02).verdict == "too_cheap"


def test_spawn_cost_is_the_median_no_op_and_unknown_when_it_fails(tmp_path: Path) -> None:
    times = iter([0.03, 0.01, 0.02, 0.05, 0.02])
    assert spawn_cost(lambda _cwd: _ok(next(times)), tmp_path) == 0.02
    assert spawn_cost(lambda _cwd: CommandRun(1, 0.01, False, ""), tmp_path) is None


def test_cpu_time_sits_next_to_wall_and_flags_parallel_runs() -> None:
    walls, cpu = timings([_ok(1.0, 3.5), _ok(1.0, 3.6), _ok(1.0, 3.4), _ok(1.0, 3.5)])
    assert walls == [1.0] * 4 and cpu == [3.5, 3.6, 3.4, 3.5]
    assert timings([_ok(1.0, 1.0), _ok(1.0)])[1] is None
    base = Side([1.0] * 4, cpu_samples=[3.5] * 4)
    head = Side([1.0] * 4, cpu_samples=[1.75] * 4)
    doc = compare_paired(base, base, head).to_json()
    assert doc["cpu"]["ratio"] == pytest.approx(0.5)
    assert doc["cpu"]["parallel"] is True
    assert doc["cpu"]["cpu_per_wall"] == pytest.approx(3.5)
    plain = Side([1.0] * 4)
    assert compare_paired(plain, plain, plain).to_json()["cpu"] is None


def test_paired_json_carries_every_field() -> None:
    head = _scaled(1.5)
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(_STEADY, head, strict=True))
    ]
    doc = _paired(_STEADY, control, head).to_json()
    assert doc["mode"] == "interleaved" and doc["paired"] is True and doc["verdict"] == "slower"
    assert set(doc) == {
        "mode", "verdict", "paired", "base", "control", "head", "ratio", "control_ratio",
        "rounds", "threshold", "threshold_rule", "too_cheap", "spawn_s", "cpu",
    }  # fmt: skip
    assert set(doc["ratio"]) == {"estimate", "low", "high", "q1", "q3", "confidence", "method"}
    assert doc["threshold_rule"] == "aa_band" and doc["control_ratio"] == {
        "median": 1.0,
        "q1": 1.0,
        "q3": 1.0,
    }
    assert doc["ratio"]["method"].startswith("bootstrap_paired_median_ratio")


def test_machine_scope_names_the_hardware_and_mismatch_ignores_the_unknown() -> None:
    scope = machine_scope()
    assert {"os", "arch", "logical_cpus", "cpu_model", "python", "host"} <= set(scope)
    assert machine_mismatch(scope, scope) == []
    assert machine_mismatch({**scope, "logical_cpus": "2"}, scope) == ["logical_cpus"]
    assert machine_mismatch({"os": scope["os"], "host": "elsewhere"}, scope) == []


def test_collect_discards_warmup_runs(tmp_path: Path) -> None:
    times = iter([9.0, 1.0, 1.1, 1.2, 1.3])
    runs = collect(lambda _cwd: _ok(next(times)), tmp_path, runs=4, warmup=1)
    assert [r.seconds for r in runs] == [1.0, 1.1, 1.2, 1.3]


def test_a_failing_run_is_an_error_not_a_timing(tmp_path: Path) -> None:
    results = iter([_ok(1.0), CommandRun(4, 0.2, False, "Traceback\nValueError: bad")])
    with pytest.raises(CommandFailedError) as caught:
        collect(lambda _cwd: next(results), tmp_path, runs=4, warmup=0)
    assert str(caught.value) == "head run 2 exited 4"
    assert caught.value.run.output_tail.endswith("ValueError: bad")


def test_a_failing_warmup_or_timeout_names_itself(tmp_path: Path) -> None:
    with pytest.raises(CommandFailedError, match="base warmup run 1 timed out"):
        collect(
            lambda _cwd: CommandRun(None, 5.0, True, ""), tmp_path, runs=4, warmup=1, side="base"
        )


def _baseline(name: str = "base") -> Baseline:
    return Baseline(
        name=name,
        command="pytest -x",
        warmup=1,
        measured_at="2026-11-18T10:00:00+00:00",
        side=Side(_STEADY, "a" * 40, True, "/repo", _scaled(0.9)),
        environment={"os": "Linux", "host": "box", "logical_cpus": "8"},
        spawn_s=0.012,
    )


def test_baseline_round_trips(tmp_path: Path) -> None:
    path = save_baseline(tmp_path, _baseline())
    assert path == tmp_path / "perf" / "base.json"
    loaded = load_baseline(tmp_path, "base")
    assert loaded == _baseline()


def test_a_baseline_saved_before_cpu_and_spawn_were_recorded_still_loads(tmp_path: Path) -> None:
    path = save_baseline(tmp_path, _baseline())
    raw = json.loads(path.read_text(encoding="utf-8"))
    for key in ("cpu_samples", "spawn_s"):
        raw.pop(key)
    path.write_text(json.dumps(raw), encoding="utf-8")
    loaded = load_baseline(tmp_path, "base")
    assert loaded.side.cpu_samples is None and loaded.spawn_s is None


def test_a_baseline_keeps_its_probe_samples_and_drops_unusable_ones(tmp_path: Path) -> None:
    probed = Baseline(**{**_baseline().__dict__, "side": _probed(_STEADY, 0.02)})
    path = save_baseline(tmp_path, probed)
    assert load_baseline(tmp_path, "base").side.probe_samples == [0.02] * 10
    raw = json.loads(path.read_text(encoding="utf-8"))
    # A baseline from before the probe, or one whose probes are not times, has no drift band.
    for value in (None, [0.02] * 3, [0.0] * 10, [None] * 10, [True] * 10, "0.02"):
        if value is None:
            raw.pop("probe_samples", None)
        else:
            raw["probe_samples"] = value
        path.write_text(json.dumps(raw), encoding="utf-8")
        assert load_baseline(tmp_path, "base").side.probe_samples is None


@pytest.mark.parametrize("name", ["../escape", "a/b", "", ".hidden", "x" * 65, "base\n"])
def test_a_baseline_name_is_a_file_name_never_a_path(tmp_path: Path, name: str) -> None:
    with pytest.raises(BaselineError):
        baseline_path(tmp_path, name)


def test_a_missing_baseline_says_how_to_save_one(tmp_path: Path) -> None:
    with pytest.raises(BaselineError, match="--save nope"):
        load_baseline(tmp_path, "nope")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update(version=99),
        # Version 1 run times ended at a sleep-poll's next wake on POSIX.
        lambda raw: raw.update(version=1),
        lambda raw: raw.update(samples=[1.0, 0.0, 1.0, 1.0]),
        lambda raw: raw.update(samples=[1.0]),
        lambda raw: raw.pop("command"),
        lambda raw: raw.update(samples="fast"),
        lambda raw: raw.update(spawn_s="quick"),
    ],
)
def test_a_damaged_baseline_is_refused(tmp_path: Path, mutate) -> None:
    path = save_baseline(tmp_path, _baseline())
    raw = json.loads(path.read_text(encoding="utf-8"))
    mutate(raw)
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(BaselineError):
        load_baseline(tmp_path, "base")


@pytest.mark.parametrize(
    ("label", "expected"),
    [("load_rows", "before-load_rows"), ("Report.render", "before-Report.render"),
     ("<lambda>", "before-lambda"), ("", "before"), (None, "before"), ("x" * 100, "before-" + "x" * 57)],
)
def test_a_baseline_name_for_any_function_is_one_perf_measure_accepts(
    tmp_path: Path, label: str | None, expected: str
) -> None:
    from repowise.core.perf_measure import baseline_name, baseline_path

    name = baseline_name(label)
    assert name == expected
    assert baseline_path(tmp_path, name).name == f"{name}.json"


def test_side_by_side_is_one_directory_apart_at_the_same_depth(tmp_path: Path) -> None:
    for name in ("base", "head", "a/pkg", "b/pkg", "b/other", "deeper/base"):
        (tmp_path / name).mkdir(parents=True)
    assert placed_apart(tmp_path / "base", tmp_path / "head") is None
    # Subdirectories of two sibling checkouts sit side by side too.
    assert placed_apart(tmp_path / "a" / "pkg", tmp_path / "b" / "pkg") is None
    # Another depth, or more than one directory apart: module lookups walk another path.
    deeper = placed_apart(tmp_path / "deeper" / "base", tmp_path / "head")
    assert deeper is not None and "not beside the head" in deeper
    two_apart = placed_apart(tmp_path / "a" / "pkg", tmp_path / "b" / "other")
    assert two_apart is not None and "not beside the head" in two_apart


def test_siblings_on_two_filesystems_are_placed_apart(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "base").mkdir()
    (tmp_path / "head").mkdir()
    devices = {str(tmp_path / "base"): 1, str(tmp_path / "head"): 2}
    monkeypatch.setattr("repowise.core.perf_measure._device", lambda path: devices[str(path)])
    reason = placed_apart(tmp_path / "base", tmp_path / "head")
    assert reason is not None and "another filesystem" in reason


def test_placed_apart_holds_any_verdict_at_noise_and_is_never_extended() -> None:
    head = _scaled(0.80)
    control = [
        b if control_repeats(r) == "base" else h
        for r, (b, h) in enumerate(zip(_STEADY, head, strict=True))
    ]
    assert _paired(_STEADY, control, head).verdict == "faster"
    held = _paired(_STEADY, control, head, apart="the base runs in /usr/lib/x")
    assert held.verdict == "noise" and not straddles(held)
    assert held.to_json()["placed_apart"] == "the base runs in /usr/lib/x"
    # Too cheap still comes first; a side-by-side document gains no key.
    assert _paired(_STEADY, control, head, apart="x", spawn_s=0.9).verdict == "too_cheap"
    assert "placed_apart" not in _paired(_STEADY, control, head).to_json()


@pytest.mark.skipif(not sys.platform.startswith("win"), reason="drive letters are Windows paths")
def test_siblings_on_two_drives_are_placed_apart(monkeypatch) -> None:
    monkeypatch.setattr("repowise.core.perf_measure._device", lambda _path: 0)
    reason = placed_apart(Path("C:/w/main"), Path("D:/w/main"))
    assert reason is not None and "another filesystem" in reason


# Recorded on Modal (4 CPU, OpenClaw 2026.12.3, `node openclaw.mjs config get gateway.port`,
# 40 paired rounds, seconds): base an install in the image layer (/usr/lib/node_modules),
# head an identical, unpatched copy made at run time (/work).
_PLACE_BASE = [2.295, 2.497, 2.291, 2.338, 2.294, 2.287, 2.448, 2.85, 2.344, 2.291, 2.291, 2.341,
               2.289, 2.242, 2.289, 2.392, 2.288, 2.338, 2.395, 2.288, 2.439, 2.338, 2.241, 2.343,
               2.341, 2.336, 2.293, 2.292, 2.34, 2.441, 2.44, 2.339, 2.395, 2.239, 2.24, 2.341,
               2.752, 2.347, 2.338, 2.291]  # fmt: skip
_PLACE_CONTROL = [2.391, 2.29, 2.285, 2.242, 2.337, 2.241, 2.541, 2.236, 2.29, 2.238, 2.244,
                  2.292, 2.293, 2.243, 2.292, 2.242, 2.293, 2.288, 2.345, 2.242, 2.243, 2.288,
                  2.294, 2.289, 2.294, 2.237, 2.29, 2.291, 2.291, 2.237, 2.296, 2.241, 2.389,
                  2.291, 2.292, 2.341, 2.743, 2.242, 2.29, 2.243]  # fmt: skip
_PLACE_HEAD = [2.241, 2.239, 2.285, 2.238, 2.339, 2.29, 2.397, 2.292, 2.291, 2.288, 2.243, 2.289,
               2.244, 2.289, 2.24, 2.24, 2.289, 2.342, 2.293, 2.238, 2.243, 2.294, 2.287, 2.241,
               2.289, 2.24, 2.24, 2.294, 2.295, 2.241, 2.335, 2.239, 2.34, 2.34, 2.287, 2.339,
               2.243, 2.291, 2.244, 2.188]  # fmt: skip


def test_recorded_identical_copies_apart_lean_where_the_control_cannot_see() -> None:
    result = _paired(_PLACE_BASE, _PLACE_CONTROL, _PLACE_HEAD, planned_rounds=20)
    # The same code, placed apart: the whole interval sits about 2% under 1, while the
    # A/A control, which repeats each checkout in its own directory, reads 1.
    assert result.interval.high < 0.99
    assert result.control_median == pytest.approx(1.0, abs=0.002)
    assert result.threshold == INTERLEAVED_FLOOR
    held = _paired(
        _PLACE_BASE, _PLACE_CONTROL, _PLACE_HEAD, planned_rounds=20, apart="/usr/lib vs /work"
    )
    assert held.verdict == "noise" and not straddles(held)


def test_recorded_side_by_side_speedup_still_reads_faster() -> None:
    # Recorded beside each other in /work: the base spins 40 ms first (`agents --help`).
    base = [1.026, 1.076, 1.081, 1.075, 1.079, 1.079, 1.079, 1.08, 1.077, 1.082, 1.077, 1.081,
            1.074, 1.08, 1.081, 1.08, 1.077, 1.081, 1.081, 1.078]  # fmt: skip
    control = [1.077, 1.028, 1.08, 1.029, 1.079, 1.029, 1.079, 1.029, 1.074, 1.028, 1.081, 1.026,
               1.079, 1.027, 1.083, 1.029, 1.081, 1.028, 1.079, 1.027]  # fmt: skip
    head = [0.978, 1.033, 1.03, 1.028, 1.027, 1.028, 1.031, 1.029, 1.029, 1.029, 1.028, 1.03,
            1.027, 1.029, 1.027, 1.028, 1.029, 1.031, 1.03, 1.029]  # fmt: skip
    result = _paired(base, control, head, planned_rounds=20)
    assert result.verdict == "faster" and result.interval.high < 0.96
    assert "placed_apart" not in result.to_json()
