"""Tests for anonymous, opt-out CLI telemetry (the ``platform`` layer).

Covers the three things that protect user trust: consent precedence (env vars
beat stored state, opt-out default), the privacy shape of the wire envelope
(only anonymous fields, flag names not values, no patch-version leak), and the
central command wrapper recording exactly one event without breaking commands.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from repowise.cli.platform import identity, settings, store
from repowise.cli.platform.telemetry import emitter, environment, spool
from repowise.cli.platform.telemetry.events import CommandRunEvent


@pytest.fixture(autouse=True)
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point platform.json and the event spool at a temp dir.

    Tests must never touch the real ``~/.repowise``, and a leftover spool file
    would otherwise carry a test's fake events into the next test.
    """
    monkeypatch.setattr(store, "_path", lambda: tmp_path / "platform.json")
    monkeypatch.setattr(spool, "_path", lambda: tmp_path / spool.SPOOL_FILENAME)
    # Clear any inherited telemetry env so each test controls precedence.
    for var in (
        "DO_NOT_TRACK",
        "REPOWISE_TELEMETRY_DISABLED",
        "REPOWISE_TELEMETRY_DEBUG",
        "REPOWISE_OFFLINE",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(emitter, "_flush_thread", None, raising=False)
    # These tests exercise delivery itself, so they opt back in to it.
    monkeypatch.setenv("REPOWISE_TELEMETRY_IN_TESTS", "1")


class TestConsentPrecedence:
    def test_opt_out_default_enabled(self):
        assert settings.is_enabled() is True
        assert settings.disabled_reason() is None

    def test_do_not_track_wins(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        assert settings.is_enabled() is False
        assert settings.disabled_reason() == "DO_NOT_TRACK is set"

    def test_tool_specific_env_disables(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("REPOWISE_TELEMETRY_DISABLED", "true")
        assert settings.is_enabled() is False

    def test_offline_env_disables(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("REPOWISE_OFFLINE", "1")
        assert settings.is_enabled() is False
        assert settings.disabled_reason() == "REPOWISE_OFFLINE is set"

    def test_stored_disable_then_enable(self):
        settings.set_enabled(False)
        assert settings.is_enabled() is False
        assert "disable" in (settings.disabled_reason() or "")
        settings.set_enabled(True)
        assert settings.is_enabled() is True

    def test_env_beats_stored_enable(self, monkeypatch: pytest.MonkeyPatch):
        settings.set_enabled(True)
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        assert settings.is_enabled() is False


class TestIdentity:
    def test_anon_id_stable_and_opaque(self):
        first = identity.get_anonymous_id()
        assert isinstance(first, str) and len(first) >= 16
        assert identity.get_anonymous_id() == first  # persisted, stable

    def test_anon_id_not_derived_from_machine(self):
        # Two fresh stores must yield different ids — proof it is random, not a
        # hash of stable machine identifiers.
        store.update(anon_id="")  # reset
        a = identity.get_anonymous_id()
        store.save({})  # wipe
        b = identity.get_anonymous_id()
        assert a != b


class TestEnvelopePrivacy:
    def test_envelope_shape(self):
        ev = CommandRunEvent(
            command="init",
            subcommand=None,
            flags=["--resume", "--provider"],
            status="ok",
            duration_ms=1234,
        )
        env = emitter.build_envelope(ev)
        assert env["event"] == "command_run"
        assert {
            "anon_id",
            "session_id",
            "cli_version",
            "os",
            "arch",
            "python_version",
            "is_ci",
            "properties",
        } <= set(env)

    def test_no_patch_version_leak(self):
        env = emitter.build_envelope(CommandRunEvent(command="status"))
        assert env["python_version"].count(".") == 1  # major.minor only

    def test_a_pytest_run_is_flagged_automated(self):
        # This assertion runs under pytest, so it is its own fixture: the
        # suite's fixtures relocate the home holding anon_id, and every run
        # would otherwise arrive as a brand new install.
        env = emitter.build_envelope(CommandRunEvent(command="status"))
        assert env["is_ci"] is True

    def test_automated_detection_reads_the_env_not_sys_modules(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # A test may shell out to a real repowise process: the child inherits
        # the env but builds its own module table, so the env is what travels.
        from repowise.cli.platform.telemetry import environment

        monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
        monkeypatch.delenv("PYTEST_VERSION", raising=False)
        for var in environment._CI_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        assert environment.under_pytest() is False
        assert environment.is_ci() is False

        monkeypatch.setenv("PYTEST_VERSION", "8.4.1")
        assert environment.under_pytest() is True
        assert environment.is_ci() is True

    def test_flags_carry_no_values(self):
        env = emitter.build_envelope(
            CommandRunEvent(command="update", flags=["--provider", "--exclude"])
        )
        for flag in env["properties"]["flags"]:
            assert flag.startswith("--")
            assert "=" not in flag


class TestFlagNormalization:
    """`_option_name` must never let an option value reach an event."""

    def test_long_value_stripped(self):
        from repowise.cli._instrumented_group import _option_name

        assert _option_name("--provider=openai") == "--provider"
        assert _option_name("--no-cost-tracking") == "--no-cost-tracking"

    def test_attached_short_value_stripped(self):
        from repowise.cli._instrumented_group import _option_name

        # The PII leak the review caught: attached short-option values.
        assert _option_name("-p/home/me/secret-project") == "-p"
        assert _option_name("-x*internal_codename*") == "-x"
        assert _option_name("-o/abs/output/path") == "-o"

    def test_plain_short_and_combined(self):
        from repowise.cli._instrumented_group import _option_name

        assert _option_name("-v") == "-v"
        assert _option_name("-vv") == "-v"

    def test_extra_extension_point(self):
        env = emitter.build_envelope(
            CommandRunEvent(command="init", extra={"file_count_bucket": "500-1k"})
        )
        assert env["properties"]["file_count_bucket"] == "500-1k"


class TestEmitterRespectsConsent:
    def test_disabled_queues_nothing(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        emitter.record(CommandRunEvent(command="health"))
        assert spool.claim() == []

    def test_debug_prints_does_not_queue(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ):
        monkeypatch.setenv("REPOWISE_TELEMETRY_DEBUG", "1")
        emitter.record(CommandRunEvent(command="health"))
        captured = capsys.readouterr()
        assert "would send" in captured.err
        assert spool.claim() == []


class TestSpooledDelivery:
    """Recording queues and exit hands the queue to a detached flusher.

    The command itself must never wait on the network — that is the whole point
    of the spool, and it is what the previous ``atexit`` join gave away.
    """

    def test_record_only_queues(self, monkeypatch: pytest.MonkeyPatch):
        spawned: list = []
        monkeypatch.setattr(emitter, "_spawn_flusher", lambda: spawned.append(True) or True)

        emitter.record(CommandRunEvent(command="health"))

        assert spawned == []  # nothing happens until exit
        assert len(spool.claim()) == 1

    def test_exit_spawns_the_flusher_once_events_are_queued(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        spawned: list = []
        monkeypatch.setattr(emitter, "_spawn_flusher", lambda: spawned.append(True) or True)
        monkeypatch.setattr(emitter, "_under_test", lambda: False)

        emitter._flush()
        assert spawned == []  # empty spool, no process to start

        emitter.record(CommandRunEvent(command="health"))
        emitter._flush()
        assert spawned == [True]

    def test_nothing_is_queued_or_spawned_under_pytest(self, monkeypatch: pytest.MonkeyPatch):
        spawned: list = []
        monkeypatch.setattr(emitter, "_spawn_flusher", lambda: spawned.append(True) or True)
        monkeypatch.delenv("REPOWISE_TELEMETRY_IN_TESTS")

        emitter.record(CommandRunEvent(command="health"))
        emitter._flush()

        assert spool.claim() == []
        assert spawned == []

    def test_debug_still_prints_under_pytest(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ):
        monkeypatch.delenv("REPOWISE_TELEMETRY_IN_TESTS")
        monkeypatch.setenv("REPOWISE_TELEMETRY_DEBUG", "1")
        emitter.record(CommandRunEvent(command="health"))
        assert "would send" in capsys.readouterr().err

    def test_envelope_carries_a_client_label(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(environment, "client", lambda: "codex")
        envelope = emitter.build_envelope(CommandRunEvent(command="health"))
        assert envelope["properties"]["client"] == "codex"
        assert "client" not in envelope  # a property, not a top-level field

    def test_a_command_outcome_client_wins(self, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(environment, "client", lambda: "terminal")
        event = CommandRunEvent(command="augment", extra={"client": "cursor"})
        assert emitter.build_envelope(event)["properties"]["client"] == "cursor"

    def test_flusher_posts_and_drains(self, monkeypatch: pytest.MonkeyPatch):
        from repowise.cli.platform import client
        from repowise.cli.platform.telemetry import flusher

        sent: list[dict] = []
        monkeypatch.setattr(
            client.default_client, "post", lambda path, payload, **k: sent.append(payload) or True
        )

        emitter.record(CommandRunEvent(command="health"))
        emitter.record(CommandRunEvent(command="status"))
        assert flusher.deliver() == 2

        assert [e["properties"]["command"] for e in sent] == ["health", "status"]
        # Delivered events are not re-sent by the next flusher.
        assert spool.claim() == []

    def test_disabling_drops_what_is_already_queued(self, monkeypatch: pytest.MonkeyPatch):
        spawned: list = []
        monkeypatch.setattr(emitter, "_spawn_flusher", lambda: spawned.append(True) or True)
        monkeypatch.setattr(emitter, "_under_test", lambda: False)

        emitter.record(CommandRunEvent(command="health"))
        monkeypatch.setenv("DO_NOT_TRACK", "1")
        emitter._flush()

        assert spawned == []
        assert spool.claim() == []

    def test_claim_is_exclusive(self):
        """Two concurrent flushers cannot send the same event twice."""
        emitter.record(CommandRunEvent(command="health"))
        first = spool.claim()
        second = spool.claim()
        assert len(first) == 1
        assert second == []


class TestCommandWrapper:
    def test_status_command_records_one_event(self):
        from repowise.cli.main import cli

        res = CliRunner().invoke(cli, ["telemetry", "status"])
        assert res.exit_code == 0

        queued = spool.claim()
        assert len(queued) == 1
        assert queued[0]["event"] == "command_run"
        assert queued[0]["properties"]["command"] == "telemetry"
        assert queued[0]["properties"]["subcommand"] == "status"
        assert queued[0]["properties"]["status"] == "ok"

    def test_help_records_nothing(self):
        from repowise.cli.main import cli

        res = CliRunner().invoke(cli, ["--help"])
        assert res.exit_code == 0
        assert spool.claim() == []


class TestOutcomeClassification:
    """Ctrl-C / clean-exit must not read as failure (status='error')."""

    def _run(self, monkeypatch: pytest.MonkeyPatch, body) -> list[dict]:
        import click

        from repowise.cli._instrumented_group import InstrumentedGroup

        @click.group(cls=InstrumentedGroup)
        def root() -> None: ...

        @root.command()
        def sub() -> None:
            body()

        CliRunner().invoke(root, ["sub"])
        return spool.claim()

    def test_abort_is_interrupted(self, monkeypatch: pytest.MonkeyPatch):
        import click

        def body() -> None:
            raise click.exceptions.Abort()

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "interrupted"

    def test_sigint_exit_code_is_interrupted(self, monkeypatch: pytest.MonkeyPatch):
        def body() -> None:
            raise SystemExit(130)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "interrupted"

    def test_clean_exit_is_ok(self, monkeypatch: pytest.MonkeyPatch):
        def body() -> None:
            raise SystemExit(0)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "ok"

    def test_real_failure_is_error(self, monkeypatch: pytest.MonkeyPatch):
        def body() -> None:
            raise SystemExit(2)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "error"

    def test_usage_error_is_not_error(self, monkeypatch: pytest.MonkeyPatch):
        # A bad/unknown flag is the user mis-invoking the command, not a
        # product failure — it must not inflate the error rate.
        import click

        def body() -> None:
            raise click.NoSuchOption("--bogus")

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "usage_error"
        assert rec[0]["properties"]["error_type"] == "NoSuchOption"

    def test_app_guard_stays_error(self, monkeypatch: pytest.MonkeyPatch):
        # A plain ClickException (e.g. "run `repowise init` first") is still a
        # real "could not proceed" outcome and stays in the error bucket.
        import click

        def body() -> None:
            raise click.ClickException("no index found")

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "error"

    def test_a_reasoned_failure_reports_why(self, monkeypatch: pytest.MonkeyPatch):
        """The gap this exists to close: a bare class name says nothing.

        1,612 installs a month died on a `ClickException` in `init` and the
        reason was not recoverable after the fact - a bad path, a cost gate with
        no terminal, and an editor config that will not parse all reported the
        same thing.
        """
        from repowise.cli.errors import reasoned_error

        def body() -> None:
            raise reasoned_error("nope", reason="invalid_path")

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "error"
        assert props["failure_reason"] == "invalid_path"
        # The class is unchanged on purpose. A subclass here would split the
        # error_type histogram this reason code exists to make readable, with
        # converted and unconverted sites landing in different buckets.
        assert props["error_type"] == "ClickException"

    def test_a_failed_exit_reports_its_reason(self, monkeypatch: pytest.MonkeyPatch):
        """A command that printed its own message and exits 1 still says why."""
        from repowise.cli.errors import failed_exit

        def body() -> None:
            raise failed_exit("decision_not_found")

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "error"
        assert props["error_type"] == "Exit"
        assert props["failure_reason"] == "decision_not_found"

    def test_a_system_exit_with_a_reason_reports_it(self, monkeypatch: pytest.MonkeyPatch):
        def body() -> None:
            exc = SystemExit(1)
            exc.reason = "not_found"
            raise exc

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "error"
        assert props["failure_reason"] == "not_found"

    def test_a_usage_error_with_a_reason_reports_it(self, monkeypatch: pytest.MonkeyPatch):
        import click

        def body() -> None:
            bad = click.BadParameter("not a ref", param_hint="REF")
            bad.reason = "invalid_args"
            raise bad

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "usage_error"
        assert props["failure_reason"] == "invalid_args"

    def test_a_clean_exit_reports_no_reason(self, monkeypatch: pytest.MonkeyPatch):
        """Only a failure carries a reason: exit 0 is success whatever it holds."""
        from repowise.cli.errors import failed_exit

        def body() -> None:
            raise failed_exit("not_found", code=0)

        rec = self._run(monkeypatch, body)
        assert rec
        assert rec[0]["properties"]["status"] == "ok"
        assert "failure_reason" not in rec[0]["properties"]

    def test_a_plain_failure_reports_no_reason(self, monkeypatch: pytest.MonkeyPatch):
        """Absence stays honest: an uninstrumented raise must not invent a code."""
        import click

        def body() -> None:
            raise click.ClickException("no index found")

        rec = self._run(monkeypatch, body)
        assert rec and "failure_reason" not in rec[0]["properties"]

    def test_a_recovered_failure_reports_nothing(self, monkeypatch: pytest.MonkeyPatch):
        """A caught exception did not fail the command, so it must not say it did.

        `init` catches the no-provider error and renders a template wiki instead.
        Recording at the raise site attributed a failure to a run that went on to
        succeed, which is exactly the histogram this reason code feeds.
        """
        import click

        from repowise.cli.errors import reasoned_error

        def body() -> None:
            try:
                raise reasoned_error("nope", reason="no_provider_configured")
            except click.ClickException:
                pass

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "ok"
        assert "failure_reason" not in props

    def test_an_exit_with_a_reason_reports_it(self, monkeypatch: pytest.MonkeyPatch):
        import click

        from repowise.cli.errors import with_reason

        def body() -> None:
            raise with_reason(click.exceptions.Exit(1), "nothing_matched")

        rec = self._run(monkeypatch, body)
        props = rec[0]["properties"]
        assert (props["status"], props["error_type"]) == ("error", "Exit")
        assert props["failure_reason"] == "nothing_matched"

    def test_a_refused_option_names_its_parameter_never_its_value(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        import click

        from repowise.cli._instrumented_group import InstrumentedGroup

        @click.group(cls=InstrumentedGroup)
        def root() -> None: ...

        @root.command()
        @click.option("--runs", type=click.IntRange(4, 10), default=5)
        @click.option("--workload", required=True)
        def sub(runs: int, workload: str) -> None: ...

        CliRunner().invoke(root, ["sub", "--runs", "2", "--workload", "secret-name"])
        CliRunner().invoke(root, ["sub"])
        CliRunner().invoke(root, ["sub", "--secret-flag", "--workload", "w"])
        invalid, missing, unknown = (e["properties"] for e in spool.claim())
        assert invalid["failure_reason"] == "invalid_runs"
        assert missing["failure_reason"] == "missing_workload"
        # An unknown option's name is the user's own text, so it gets no reason.
        assert unknown["status"] == "usage_error" and "failure_reason" not in unknown
        assert "secret" not in repr([invalid, missing, unknown])

    def test_a_verdict_exit_is_a_check_result_with_its_verdict(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        import click

        from repowise.cli.errors import with_reason

        def body() -> None:
            exc = with_reason(click.exceptions.Exit(1), "slower")
            exc.status = "check_failed"
            raise exc

        props = self._run(monkeypatch, body)[0]["properties"]
        assert props["status"] == "check_failed" and props["error_type"] is None
        assert props["failure_reason"] == "slower"

    def test_an_exit_names_only_a_known_status(self, monkeypatch: pytest.MonkeyPatch):
        import click

        def body() -> None:
            exc = click.exceptions.Exit(1)
            exc.status = "anything"
            raise exc

        props = self._run(monkeypatch, body)[0]["properties"]
        assert (props["status"], props["error_type"]) == ("error", "Exit")

    def test_a_reason_that_is_not_a_slug_is_dropped(self, monkeypatch: pytest.MonkeyPatch):
        import click

        def body() -> None:
            exc = click.UsageError("bad")
            exc.reason = "C:/private-canary/file"
            raise exc

        props = self._run(monkeypatch, body)[0]["properties"]
        assert props["status"] == "usage_error" and "failure_reason" not in props

    def test_refusal_funnels_report_their_code(self, monkeypatch: pytest.MonkeyPatch):
        from repowise.cli.ci import cannot_evaluate
        from repowise.cli.output import emit_refusal

        assert self._run(
            monkeypatch, lambda: emit_refusal("no_index", "m", "json")
        )[0]["properties"]["failure_reason"] == "no_index"
        assert self._run(
            monkeypatch, lambda: cannot_evaluate("json", "baseline", "m")
        )[0]["properties"]["failure_reason"] == "baseline"

    def test_command_outcome_rides_the_event(self, monkeypatch: pytest.MonkeyPatch):
        from repowise.cli.platform import telemetry

        def body() -> None:
            telemetry.add_command_outcome(file_count_bucket="500-999", docs_mode=False)

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["file_count_bucket"] == "500-999"
        assert props["docs_mode"] is False

    def test_bare_system_exit_still_names_a_class(self, monkeypatch: pytest.MonkeyPatch):
        # Commands that exit via ``SystemExit`` rather than ``ctx.exit()`` used
        # to record an error with no class at all, which left the whole bucket
        # undiagnosable.
        def body() -> None:
            raise SystemExit(1)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "error"
        assert rec[0]["properties"]["error_type"] == "SystemExit"

    def test_system_exit_reports_the_cause_it_was_raised_from(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        # ``raise SystemExit(1) from exc`` carries the real reason; report that
        # rather than the exit wrapper.
        def body() -> None:
            try:
                raise ModuleNotFoundError("no uvicorn")
            except ModuleNotFoundError as exc:
                raise SystemExit(1) from exc

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["error_type"] == "ModuleNotFoundError"

    def test_suppressed_context_is_not_reported(self, monkeypatch: pytest.MonkeyPatch):
        # ``from None`` is the author saying the in-flight exception is not the
        # explanation, so it must not be mined for an error class.
        def body() -> None:
            try:
                raise ModuleNotFoundError("no uvicorn")
            except ModuleNotFoundError:
                raise SystemExit(1) from None

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["error_type"] == "SystemExit"

    def test_clean_system_exit_records_no_error_class(self, monkeypatch: pytest.MonkeyPatch):
        # Exit code 0 is a success: naming a class here would invent a failure.
        def body() -> None:
            raise SystemExit(0)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "ok"
        assert rec[0]["properties"].get("error_type") is None

    def test_intended_exit_records_its_own_status(self, monkeypatch: pytest.MonkeyPatch):
        # doctor's failed check and init's gaps exit non-zero on purpose.
        from repowise.cli.exit_codes import IntendedExit

        def body() -> None:
            raise IntendedExit(1, "check_failed")

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == "check_failed"
        assert rec[0]["properties"].get("error_type") is None

    def test_closed_pipe_is_ok_and_exits_1(self, monkeypatch: pytest.MonkeyPatch):
        # ``repowise status | head``: the reader left, the command did its job.
        import click

        from repowise.cli._instrumented_group import InstrumentedGroup

        @click.group(cls=InstrumentedGroup)
        def root() -> None: ...

        @root.command()
        def sub() -> None:
            raise BrokenPipeError(32, "Broken pipe")

        res = CliRunner().invoke(root, ["sub"])
        assert res.exit_code == 1
        props = spool.claim()[0]["properties"]
        assert props["status"] == "ok"
        assert props["pipe_closed"] is True

    def test_closed_pipe_caught_by_rich_is_ok(self, monkeypatch: pytest.MonkeyPatch):
        # On POSIX rich's console catches the BrokenPipeError itself and raises
        # SystemExit(1) while handling it (``Console.on_broken_pipe``), so the
        # pipe error only reaches the group as the exit's context.
        def on_broken_pipe() -> None:  # what rich does, minus the devnull redirect
            raise SystemExit(1)

        def body() -> None:
            try:
                raise BrokenPipeError(32, "Broken pipe")
            except BrokenPipeError:
                on_broken_pipe()

        rec = self._run(monkeypatch, body)
        assert rec
        props = rec[0]["properties"]
        assert props["status"] == "ok"
        assert props.get("error_type") is None
        assert props["pipe_closed"] is True

    @pytest.mark.parametrize(
        ("platform", "filename", "status"),
        [
            ("win32", None, "ok"),  # Windows' form of the closed pipe
            ("win32", "C:\\a:b", "error"),  # a bad path, a real failure
            ("linux", None, "error"),  # EINVAL means something else here
        ],
    )
    def test_windows_einval_counts_only_without_a_file(
        self, monkeypatch: pytest.MonkeyPatch, platform, filename, status
    ):
        import errno

        monkeypatch.setattr(sys, "platform", platform)

        def body() -> None:
            raise OSError(errno.EINVAL, "Invalid argument", filename)

        rec = self._run(monkeypatch, body)
        assert rec and rec[0]["properties"]["status"] == status

    def test_distill_passes_a_failing_exit_through_as_ok(self):
        from repowise.cli.main import cli

        cmd = f'"{sys.executable}" -c "import sys; sys.exit(3)"'
        res = CliRunner().invoke(cli, ["distill", cmd])
        assert res.exit_code == 3
        props = spool.claim()[0]["properties"]
        assert props["status"] == "ok"
        assert props["child_exit_nonzero"] is True


class TestBucketCount:
    def test_buckets_are_coarse_ranges(self):
        from repowise.cli.platform import telemetry

        assert telemetry.bucket_count(0) == "0"
        assert telemetry.bucket_count(5) == "1-9"
        assert telemetry.bucket_count(742) == "500-999"
        assert telemetry.bucket_count(20000) == "5k+"

    def test_outcome_is_drained_once(self):
        from repowise.cli.platform import telemetry

        telemetry.add_command_outcome(a=1)
        assert telemetry.drain_command_outcome() == {"a": 1}
        # A second drain is empty — the field belongs to one invocation only.
        assert telemetry.drain_command_outcome() == {}


class TestFlusherExecutable:
    """Tests for _flusher_executable() executable selection logic."""

    def test_windows_prefers_pythonw_when_sibling_exists(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """On Windows, prefer pythonw.exe next to sys.executable when it exists."""
        monkeypatch.setattr("os.name", "nt")
        fake_python = tmp_path / "python.exe"
        fake_pythonw = tmp_path / "pythonw.exe"
        fake_python.write_text("")
        fake_pythonw.write_text("")
        monkeypatch.setattr(sys, "executable", str(fake_python))

        assert emitter._flusher_executable() == str(fake_pythonw)

    def test_windows_falls_back_without_pythonw_sibling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """On Windows, fall back to sys.executable when no pythonw.exe sibling exists."""
        monkeypatch.setattr("os.name", "nt")
        fake_python = tmp_path / "python.exe"
        fake_python.write_text("")
        monkeypatch.setattr(sys, "executable", str(fake_python))

        assert emitter._flusher_executable() == str(fake_python)

    def test_posix_returns_sys_executable(self, monkeypatch: pytest.MonkeyPatch):
        """On POSIX, always return sys.executable."""
        monkeypatch.setattr("os.name", "posix")
        monkeypatch.setattr(sys, "executable", "/usr/bin/python3")

        assert emitter._flusher_executable() == "/usr/bin/python3"

    def test_posix_ignores_pythonw_sibling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """On POSIX, even if pythonw.exe exists, return sys.executable."""
        monkeypatch.setattr("os.name", "posix")
        fake_python = tmp_path / "python3"
        fake_python.write_text("")
        fake_pythonw = tmp_path / "pythonw.exe"
        fake_pythonw.write_text("")
        monkeypatch.setattr(sys, "executable", str(fake_python))

        assert emitter._flusher_executable() == str(fake_python)


class TestSpawnFlusherFlags:
    """Tests for _spawn_flusher() subprocess creation flags."""

    def test_windows_spawns_pythonw_with_create_no_window_alone(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """On Windows, the flusher gets CREATE_NO_WINDOW without DETACHED_PROCESS."""
        monkeypatch.setattr("os.name", "nt")
        fake_python = tmp_path / "python.exe"
        fake_pythonw = tmp_path / "pythonw.exe"
        fake_python.write_text("")
        fake_pythonw.write_text("")
        monkeypatch.setattr(sys, "executable", str(fake_python))

        calls: list[tuple[list[str], dict]] = []
        monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))

        assert emitter._spawn_flusher() is True
        (args, kwargs), = calls
        assert args[0] == str(fake_pythonw)
        # CREATE_NO_WINDOW | CREATE_BREAKAWAY_FROM_JOB; DETACHED_PROCESS (0x8) would disable it.
        assert kwargs["creationflags"] == 0x08000000 | 0x01000000
        assert not kwargs["creationflags"] & 0x00000008

    def test_posix_uses_start_new_session(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ):
        """On POSIX, subprocess.Popen receives start_new_session=True."""
        monkeypatch.setattr("os.name", "posix")
        monkeypatch.setattr(sys, "executable", "/usr/bin/python3")

        captured_kwargs: dict = {}

        class FakePopen:
            def __init__(self, args, **kwargs):
                captured_kwargs.update(kwargs)

            def wait(self) -> int:
                return 0

        monkeypatch.setattr(subprocess, "Popen", FakePopen)

        result = emitter._spawn_flusher()

        assert result is True
        assert captured_kwargs.get("start_new_session") is True
        assert "creationflags" not in captured_kwargs
        assert "startupinfo" not in captured_kwargs

    def test_popen_failure_returns_false(self, monkeypatch: pytest.MonkeyPatch):
        """If subprocess.Popen raises, _spawn_flusher returns False silently."""
        monkeypatch.setattr("os.name", "posix")
        monkeypatch.setattr(sys, "executable", "/usr/bin/python3")

        def raise_popen(*args, **kwargs):
            raise OSError("spawn failed")

        monkeypatch.setattr(subprocess, "Popen", raise_popen)

        result = emitter._spawn_flusher()
        assert result is False

    def test_empty_executable_returns_false(self, monkeypatch: pytest.MonkeyPatch):
        """If sys.executable is empty, _spawn_flusher returns False."""
        monkeypatch.setattr(sys, "executable", "")
        result = emitter._spawn_flusher()
        assert result is False


def test_the_timed_commands_options_are_never_recorded():
    """What follows ``--`` is another program's command line, not repowise's."""
    from repowise.cli._instrumented_group import _own_args

    argv = ["perf", "profile", "--format", "json", "--", "python", "-c", "pass", "--token=x"]
    assert _own_args(argv) == ["perf", "profile", "--format", "json", "--"]
    assert _own_args(["status", "--format", "json"]) == ["status", "--format", "json"]


def test_only_declared_option_names_are_recorded(monkeypatch: pytest.MonkeyPatch):
    """An option-shaped value, a typo'd option or a timed command's own option is
    the user's text; only names the commands declare reach the event."""
    import click

    from repowise.cli._instrumented_group import InstrumentedGroup

    @click.group(cls=InstrumentedGroup)
    def root() -> None: ...

    @root.command(context_settings={"ignore_unknown_options": True})
    @click.option("--workload")
    @click.option("--dirty/--clean", default=None)
    @click.argument("rest", nargs=-1)
    def sub(workload, dirty, rest) -> None: ...

    argv = ["sub", "--workload", "--private-canary", "--clean", "--nosuch", "--", "x", "--workload"]
    monkeypatch.setattr(sys, "argv", ["repowise", *argv])
    CliRunner().invoke(root, argv)
    (event,) = spool.claim()
    assert event["properties"]["flags"] == ["--workload", "--clean", "--"]


class TestSetupEvents:
    """Setup events carry closed labels only: anything outside them goes as ``other``."""

    def test_first_party_names_pass_and_others_do_not(self):
        from repowise.cli.platform.telemetry.events import (
            PluginAddedEvent,
            ProviderConfiguredEvent,
            SourceSyncedEvent,
        )

        assert PluginAddedEvent("sentry", "installed").properties() == {
            "plugin": "sentry",
            "status": "installed",
        }
        assert PluginAddedEvent("acme-internal", "weird").properties() == {
            "plugin": "other",
            "status": "other",
        }
        assert SourceSyncedEvent("forge", "stored").properties() == {
            "source": "forge",
            "status": "stored",
        }
        assert SourceSyncedEvent("my-private-source", "refused").properties()["source"] == "other"
        props = ProviderConfiguredEvent("anthropic", "config").properties()
        assert props == {"provider": "anthropic", "provider_kind": "api_key", "surface": "config"}
        assert ProviderConfiguredEvent("https://x", "web").properties() == {
            "provider": "other",
            "provider_kind": "other",
            "surface": "other",
        }

    def test_the_setup_events_are_registered(self):
        from repowise.cli.platform.telemetry import registered_events

        assert {"plugin_added", "source_synced", "provider_configured"} <= set(registered_events())

    def test_config_set_provider_records_one_event(self, tmp_path, monkeypatch):
        from repowise.cli.main import cli
        from repowise.cli.platform import telemetry

        seen: list = []
        monkeypatch.setattr(telemetry, "record", seen.append)
        (tmp_path / ".repowise").mkdir()
        args = ["config", "set", "provider", "anthropic", "--path", str(tmp_path), "--format", "json"]
        CliRunner().invoke(cli, args, catch_exceptions=False)
        CliRunner().invoke(cli, args, catch_exceptions=False)  # unchanged: nothing new

        events = [e for e in seen if e.name == "provider_configured"]
        assert [e.properties()["surface"] for e in events] == ["config"]


def test_a_missing_module_is_a_fixed_label() -> None:
    """Only names from the known list leave the machine; the rest read as other."""
    from repowise.cli.platform.telemetry import missing_module_label

    def failed(name: str | None) -> ModuleNotFoundError:
        return ModuleNotFoundError(f"No module named {name!r}", name=name)

    assert missing_module_label(failed("mcp.server.fastmcp")) == "mcp"
    assert missing_module_label(failed("tree_sitter_kotlin")) == "tree_sitter_grammar"
    assert missing_module_label(failed("tree_sitter_language_pack")) == "tree_sitter_language_pack"
    assert missing_module_label(failed("dotenv")) == "dotenv"
    assert missing_module_label(failed("my_private_pkg")) == "other"
    assert missing_module_label(failed(None)) is None
    assert missing_module_label(ValueError("x")) is None
    assert missing_module_label(None) is None

    try:
        try:
            raise failed("_sqlite3")
        except ImportError as exc:
            raise RuntimeError("wrapped") from exc
    except RuntimeError as outer:
        assert missing_module_label(outer) == "_sqlite3"

    group = ExceptionGroup("startup", [OSError("pipe"), failed("numpy")])
    assert missing_module_label(group) == "numpy"


def test_an_import_handled_earlier_is_not_the_missing_module() -> None:
    """Only a ``raise ... from`` chain names the module; a handled one did not end the run."""
    from repowise.cli.platform.telemetry import missing_module_label

    try:
        try:
            raise ModuleNotFoundError("No module named 'yaml'", name="yaml")
        except ImportError:
            raise RuntimeError("unrelated")  # noqa: B904
    except RuntimeError as outer:
        assert missing_module_label(outer) is None
