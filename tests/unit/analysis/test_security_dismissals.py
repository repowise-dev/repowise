"""``.repowise/security-dismissals.yaml``: the file, its rules and the one matcher."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from repowise.core.analysis.security.dismissals import (
    BY_DISMISSAL,
    Dismissal,
    DismissalsError,
    apply_dismissals,
    dismissals_path,
    load_dismissals,
    render_dismissals,
    write_dismissals,
)
from repowise.core.analysis.security.suppression import span_silenced
from repowise.core.analysis.security_gate import (
    ChangeScan,
    SarifExtras,
    apply_dismissal_file,
    evaluate,
    render_markdown,
    render_sarif,
)
from repowise.core.analysis.security_scan import scan_source_map

TODAY = date(2026, 12, 11)
FP = "c4e2a8107f3b9d12a6e5c0b4f8d21e77"
KEY = "AKIA" + "QZXNRTVYWMPKLBHG"


def _d(**kw) -> Dismissal:
    base = {
        "reason": "false_positive",
        "fingerprint": FP,
        "kind": "eval_call",
        "path": "tools/repl.py",
        "note": "Input is a constant table.",
        "dismissed_by": "Jane <jane@example.com>",
        "dismissed_at": date(2026, 12, 1),
    }
    return Dismissal(**{**base, **kw})


def _row(**kw) -> dict:
    base = {
        "file_path": "tools/repl.py",
        "line_number": 18,
        "kind": "eval_call",
        "severity": "med",
        "snippet": "eval(x)",
        "fingerprint": FP,
        "commit": None,
    }
    return {**base, **kw}


# --- rules ---------------------------------------------------------------


def test_a_well_formed_entry_has_no_problems_and_an_id_from_its_fingerprint():
    d = _d()
    assert d.problems() == []
    assert d.id == "d-c4e2a810"


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"reason": "wont_fix"}, "reason must be one of"),
        ({"reason": "accepted_risk"}, "accepted_risk needs expires"),
        (
            {"reason": "accepted_risk", "expires": date(2028, 1, 1)},
            "at most 365 days after dismissed_at",
        ),
        ({"kind": "aws_access_key", "reason": "test_fixture"}, "provider key format"),
        ({"kind": "aws_access_key", "reason": "accepted_risk"}, "provider key format"),
        ({"reason": "revoked"}, "revoked is for a secret"),
        ({"dismissed_by": ""}, "dismissed_by (or proposed_by"),
        ({"dismissed_at": None}, "dismissed_at"),
        ({"fingerprint": "abc"}, "32 hex characters"),
        ({"note": "x" * 501}, "longer than 500"),
    ],
)
def test_each_rule_refuses_an_entry_that_breaks_it(change, says):
    assert any(says in p for p in _d(**change).problems())


def test_a_provider_key_may_be_a_false_positive_or_revoked():
    assert _d(kind="stripe_key", reason="revoked").problems() == []
    assert _d(kind="stripe_key", reason="false_positive").problems() == []


def test_a_path_scope_needs_kinds_and_refuses_star_and_provider_keys():
    ok = Dismissal(
        reason="accepted_risk",
        paths=("examples/**",),
        kinds=("sql_fstring",),
        note="Samples.",
        dismissed_by="Jane",
        dismissed_at=TODAY,
        expires=date(2027, 6, 11),
    )
    assert ok.problems() == []
    assert ok.id.startswith("d-") and len(ok.id) == 10
    assert any("paths with kinds" in p for p in Dismissal(reason="false_positive", paths=("a/**",)).problems())
    star = Dismissal(reason="false_positive", paths=("a/**",), kinds=("*",), dismissed_by="J", dismissed_at=TODAY)
    assert any("ignore_kinds" in p for p in star.problems())
    keys = Dismissal(
        reason="false_positive", paths=("a/**",), kinds=("github_token",), dismissed_by="J", dismissed_at=TODAY
    )
    assert any("one finding at a time" in p for p in keys.problems())


# --- the matcher ---------------------------------------------------------


def test_a_matching_dismissal_moves_the_row_to_dismissed_with_who_why_and_until_when():
    row = _row()
    applied = apply_dismissals([row], [_d(expires=date(2027, 1, 1))], TODAY)
    assert applied.kept == [] and applied.lapsed == []
    (out,) = applied.dismissed
    assert out["source"] == BY_DISMISSAL and out["reason"] == "false_positive"
    assert out["dismissal"] == {
        "id": "d-c4e2a810",
        "reason": "false_positive",
        "note": "Input is a constant table.",
        "by": "Jane <jane@example.com>",
        "at": "2026-12-01",
        "expires": "2027-01-01",
        "source": "file",
    }
    assert "source" not in row  # the input is never changed


def test_an_expired_dismissal_stops_applying_and_says_so():
    applied = apply_dismissals([_row()], [_d(expires=date(2026, 12, 10))], TODAY)
    assert applied.dismissed == []
    (kept,) = applied.kept
    assert kept["dismissal_lapsed"].startswith("dismissal d-c4e2a810 expired 2026-12-10")
    assert applied.lapsed == [kept]
    # The last day still counts.
    assert apply_dismissals([_row()], [_d(expires=TODAY)], TODAY).dismissed


def test_a_proposal_never_silences():
    proposal = _d(dismissed_by="", proposed_by="agent:claude_code")
    applied = apply_dismissals([_row()], [proposal], TODAY)
    assert applied.dismissed == [] and applied.lapsed == []


def test_a_high_finding_needs_a_note_and_a_provider_key_a_provider_reason():
    high = _row(severity="high")
    assert "has no note" in apply_dismissals([high], [_d(note="")], TODAY).kept[0]["dismissal_lapsed"]
    key = _row(kind="aws_access_key", severity="high")
    hand_written = _d(kind="", reason="test_fixture")
    assert "cannot dismiss a provider key" in apply_dismissals([key], [hand_written], TODAY).kept[0][
        "dismissal_lapsed"
    ]
    assert apply_dismissals([key], [_d(kind="aws_access_key", reason="revoked")], TODAY).dismissed


def test_a_path_scope_covers_its_kinds_under_its_globs_only():
    scope = Dismissal(
        reason="test_fixture",
        paths=("examples/**",),
        kinds=("eval_call",),
        dismissed_by="J",
        dismissed_at=TODAY,
    )
    inside = _row(file_path="examples/app/x.py", fingerprint="1" * 32)
    outside = _row(file_path="src/x.py", fingerprint="2" * 32)
    other_kind = _row(file_path="examples/x.py", kind="os_system", fingerprint="3" * 32)
    applied = apply_dismissals([inside, outside, other_kind], [scope], TODAY)
    assert [r["file_path"] for r in applied.dismissed] == ["examples/app/x.py"]
    assert len(applied.kept) == 2


def test_the_first_store_listed_wins():
    app = _d(source="app", id="7f1c", note="From the app.")
    applied = apply_dismissals([_row()], [_d(), app], TODAY)
    assert applied.dismissed[0]["dismissal"]["source"] == "file"


# --- the file ------------------------------------------------------------


def test_the_file_round_trips_to_the_same_bytes(tmp_path):
    entries = [
        _d(),
        _d(fingerprint="0" * 32, kind="stripe_key", reason="revoked", path="deploy/env.sh"),
    ]
    assert write_dismissals(tmp_path, entries, expected_raw="")
    loaded, raw = load_dismissals(tmp_path)
    assert raw == render_dismissals(loaded)
    assert [d.id for d in loaded] == ["d-00000000", "d-c4e2a810"]
    assert not write_dismissals(tmp_path, list(reversed(loaded)), expected_raw=raw)
    assert "dismissed_at: 2026-12-01\n" in raw


def test_a_file_changed_since_it_was_read_is_not_overwritten(tmp_path):
    write_dismissals(tmp_path, [_d()], expected_raw="")
    with pytest.raises(DismissalsError, match="changed since"):
        write_dismissals(tmp_path, [], expected_raw="")


def _file(tmp_path, text: str):
    path = dismissals_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_newer_format_or_an_invalid_entry_refuses_the_whole_file(tmp_path):
    _file(tmp_path, "version: 2\ndismissals: []\n")
    with pytest.raises(DismissalsError, match="format version 2"):
        load_dismissals(tmp_path)
    _file(tmp_path, "version: 1\ndismissals:\n- fingerprint: " + FP + "\n  reason: nope\n")
    with pytest.raises(DismissalsError, match="reason must be one of"):
        load_dismissals(tmp_path)
    _file(tmp_path, "version: 1\ndismissals:\n- expires: tomorrow\n")
    with pytest.raises(DismissalsError, match="must be a date"):
        load_dismissals(tmp_path)


def test_unknown_keys_are_ignored_and_a_missing_file_is_empty(tmp_path):
    assert load_dismissals(tmp_path) == ([], "")
    _file(
        tmp_path,
        "version: 1\ndismissals:\n"
        f"- fingerprint: {FP}\n  reason: false_positive\n  dismissed_by: J\n"
        "  dismissed_at: 2026-12-01\n  ticket: SEC-1\n",
    )
    (d,) = load_dismissals(tmp_path)[0]
    assert d.fingerprint == FP


# --- markers -------------------------------------------------------------


def test_a_marker_on_any_line_of_the_span_or_its_closing_line_silences_it():
    lines = ["subprocess.run(", "    cmd,", "    shell=True,", ")  # repowise-security-ignore"]
    assert span_silenced(lines, 1, 3, "subprocess_shell_true")
    lines = ["subprocess.run(  # repowise-security-ignore", "    cmd, shell=True)"]
    assert span_silenced(lines, 1, 2, "subprocess_shell_true")
    assert not span_silenced(["a = 1", "eval(x)", "b = 2  # repowise-security-ignore"], 2, 2, "eval_call")


def test_the_next_line_marker_silences_the_line_below_with_its_kinds():
    lines = ["# repowise-security-ignore-next-line: eval_call", "eval(x)"]
    assert span_silenced(lines, 2, 2, "eval_call")
    assert not span_silenced(lines, 2, 2, "os_system")
    assert not span_silenced(["# repowise-security-ignore-next-line:", "eval(x)"], 2, 2, "eval_call")
    # The next-line token does not read as a same-line marker.
    assert not span_silenced(["eval(x)  # repowise-security-ignore-next-line"], 1, 1, "eval_call")


# --- the gate and the stored scan ----------------------------------------


def test_the_gate_lists_a_dismissed_finding_with_its_reason_in_every_format():
    scan = ChangeScan([_row(severity="high")], files_scanned=1, commits_scanned=1)
    scan, lapsed = apply_dismissal_file(scan, [_d()])
    assert scan.findings == [] and lapsed == []
    gate = evaluate(scan.findings, suppressed=scan.suppressed)
    assert gate.passed
    (entry,) = gate.to_dict()["suppressed"]
    assert entry["source"] == "dismissal" and entry["dismissal"]["id"] == "d-c4e2a810"
    md = render_markdown(gate, label="x", files_scanned=1, commits_scanned=1)
    assert "1 dismissed (.repowise/security-dismissals.yaml)" in md
    assert "dismissed false_positive: Input is a constant table." in md
    sarif = render_sarif([], tool_version="0", extras=SarifExtras(gate.suppressed))
    (result,) = sarif["runs"][0]["results"]
    (suppression,) = result["suppressions"]
    assert suppression["kind"] == "external" and suppression["status"] == "accepted"
    assert suppression["justification"].startswith("false_positive: Input is a constant table.")


def test_a_lapsed_dismissal_keeps_the_note_as_written_in_the_message():
    from repowise.core.analysis.security_gate import github_annotations

    scan = ChangeScan([_row(severity="high")], files_scanned=1, commits_scanned=1)
    scan, _ = apply_dismissal_file(scan, [_d(note="Known SQL issue in ORM", expires=date(2020, 1, 1))])
    gate = evaluate(scan.findings)
    (line,) = github_annotations(scan.findings, gate)
    assert "Dismissal d-c4e2a810 expired 2020-01-01" in line
    assert "Known SQL issue in ORM" in line and "Jane <jane@example.com>" in line


def test_a_lapsed_dismissal_keeps_the_finding_failing_and_says_why():
    scan = ChangeScan([_row(severity="high")], files_scanned=1, commits_scanned=1)
    scan, lapsed = apply_dismissal_file(scan, [_d(expires=date(2020, 1, 1))])
    gate = evaluate(scan.findings)
    assert not gate.passed and len(lapsed) == 1
    md = render_markdown(gate, label="x", files_scanned=1, commits_scanned=1)
    assert "dismissal d-c4e2a810 expired 2020-01-01" in md


def test_the_stored_scan_drops_a_dismissed_finding(tmp_path):
    source = f'key = "{KEY}"\nos.system(cmd)\n'
    files = {"app/deploy.py": source}
    info = SimpleNamespace(path="app/deploy.py", abs_path=str(tmp_path / "app" / "deploy.py"))
    parsed = [SimpleNamespace(file_info=info, symbols=[])]
    by_file, _ = scan_source_map(parsed, files)
    assert {f["kind"] for f in by_file["app/deploy.py"]} == {"aws_access_key", "os_system"}

    from repowise.core.analysis.security.fingerprint import row_fingerprint
    from repowise.core.analysis.security_scan import source_lines

    key = next(f for f in by_file["app/deploy.py"] if f["kind"] == "aws_access_key")
    fp = row_fingerprint("app/deploy.py", key, source_lines(source))
    revoked = _d(fingerprint=fp, kind="aws_access_key", reason="revoked", path="app/deploy.py")
    write_dismissals(tmp_path, [revoked], expected_raw="")
    by_file, _ = scan_source_map(parsed, files)
    assert [f["kind"] for f in by_file["app/deploy.py"]] == ["os_system"]


def test_dismissed_rows_sit_beside_turned_off_kinds_in_one_suppressed_list():
    turned_off = _row(fingerprint="9" * 32, kind="weak_hash", source="ignore_kinds", reason="turned off in config")
    scan = ChangeScan([_row()], files_scanned=1, commits_scanned=1, suppressed=[turned_off])
    scan, _ = apply_dismissal_file(scan, [_d()])
    gate = evaluate(scan.findings, suppressed=scan.suppressed)
    assert [e["source"] for e in gate.to_dict()["suppressed"]] == ["ignore_kinds", "dismissal"]
    md = render_markdown(gate, label="x", files_scanned=1, commits_scanned=1)
    assert "1 finding of a kind turned off in config" in md and "1 dismissed" in md
    assert "Suppressed (security.ignore_kinds or .repowise/security-dismissals.yaml)" in md
    results = render_sarif([], tool_version="0", extras=SarifExtras(gate.suppressed))["runs"][0]["results"]
    assert all(r["suppressions"][0]["kind"] == "external" for r in results)
