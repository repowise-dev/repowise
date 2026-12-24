"""``repowise check``: policies.yaml over a change, and the gates without one."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest

from repowise.cli.commands.check_cmd import check_command
from repowise.cli.commands.security_cmd import security_command
from repowise.core.components import read_catalog
from repowise.core.policy import component_matchers, evaluate, parse_policy
from repowise.core.policy.interim_evidence import _known_components
from tests.unit.analysis.test_security_gate_extras import KEY, _git, _write, init_repo
from tests.unit.cli.test_format_json_rollout import _split_runner

CATALOG = """\
apiVersion: backstage.io/v1alpha1
kind: Component
metadata:
  name: payments
  annotations:
    repowise.dev/paths: src/pay/**
    repowise.dev/criticality: critical
    repowise.dev/tags: pci
spec: {type: service, lifecycle: production, owner: group:default/payments-team}
"""

AGENT_PCI = """\
rules:
  - name: agent-pci
    match:
      components: {tags: [pci]}
    when: {attribution: agent}
    action: fail
"""


@pytest.fixture
def repo(tmp_path):
    root = init_repo(tmp_path)
    (root / ".repowise").mkdir()
    (root / "src" / "pay").mkdir(parents=True)
    return root


def _commit(repo, name: str, text: str, message: str = "change") -> None:
    _write(repo, name, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _policy(repo, text: str) -> None:
    (repo / ".repowise" / "policies.yaml").write_text(text, encoding="utf-8")


def _check(repo, *args: str):
    return _split_runner().invoke(check_command, ["main...HEAD", "--path", str(repo), *args])


def _agent_change(repo) -> None:
    _write(repo, ".repowise/components.yaml", CATALOG)
    _commit(repo, "src/pay/charge.py", "x = 1\n", "add charge\n\nGenerated with Claude Code")


def test_no_policy_file_has_nothing_to_evaluate(repo):
    _commit(repo, "app.py", "x = 2\n")
    table = _check(repo)
    assert table.exit_code == 0, table.output
    assert "nothing to evaluate" in table.output

    doc = json.loads(_check(repo, "--format", "json").stdout)
    assert doc["results"] == [] and doc["policy_file"] is None
    sarif = json.loads(_check(repo, "--format", "sarif").stdout)
    assert sarif["version"] == "2.1.0" and sarif["runs"][0]["results"] == []


def test_existing_gates_are_unchanged_with_or_without_a_policy(repo):
    _commit(repo, "cfg.py", f"AWS = '{KEY}'\n")
    args = ["check", "main...HEAD", "--path", str(repo), "--format", "json"]
    before = _split_runner().invoke(security_command, args)
    _policy(repo, "rules: [{name: sec, gate: security, action: warn}]")
    after = _split_runner().invoke(security_command, args)
    assert before.exit_code == after.exit_code == 1
    assert before.stdout == after.stdout


def test_agent_change_to_a_pci_component_fails(repo, tmp_path):
    _agent_change(repo)
    _policy(repo, AGENT_PCI)
    sarif_file, junit_file = tmp_path / "out.sarif", tmp_path / "out.xml"
    result = _check(
        repo, "--format", "json", "--sarif-file", str(sarif_file), "--junit-file", str(junit_file)
    )
    assert result.exit_code == 1, result.output
    doc = json.loads(result.stdout)
    (row,) = doc["results"]
    assert row["outcome"] == "triggered" and row["components"] == ["payments"]
    assert row["locations"] == [{"path": "src/pay/charge.py", "line": None}]
    kinds = {i["kind"]: i for i in doc["evidence"]["items"]}
    assert kinds["provenance"]["value"]["label"] == "agent"
    assert kinds["reaching_tests"]["status"] == "unknown"  # no index

    sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
    assert sarif["runs"][0]["results"][0]["level"] == "error"
    suite = ET.fromstring(junit_file.read_text(encoding="utf-8")).find("testsuite")
    assert suite.get("failures") == "1"


def test_an_unattributed_change_passes_and_missing_evidence_never_fails(repo):
    _write(repo, ".repowise/components.yaml", CATALOG)
    _commit(repo, "src/pay/charge.py", "x = 1\n", "add charge")
    _policy(
        repo,
        AGENT_PCI
        + """\
  - name: untested-pci
    match: {components: {tags: [pci]}}
    when: {reaching_tests: missing}
    action: fail
""",
    )
    result = _check(repo)
    assert result.exit_code == 0, result.output
    assert "agent-pci" in result.output and "not evaluated" in result.output.lower()


def test_security_gate_wrapped_as_a_rule(repo):
    _policy(repo, "rules: [{name: no-secrets, gate: security, with: {fail_on: high}}]")
    _commit(repo, "app.py", "x = 2\n")
    clean = _check(repo, "--format", "junit")
    assert clean.exit_code == 0, clean.output
    assert ET.fromstring(clean.stdout).find("testsuite").get("failures") == "0"

    _commit(repo, "cfg.py", f"AWS = '{KEY}'\n")
    dirty = _check(repo, "--format", "json")
    assert dirty.exit_code == 1, dirty.output
    (row,) = json.loads(dirty.stdout)["results"]
    assert row["outcome"] == "triggered" and row["locations"][0]["path"] == "cfg.py"
    assert "repowise security check --fail-on=high main...HEAD" in row["message"]
    assert row["locations"][0]["fingerprint"]


@pytest.mark.parametrize(
    ("policy", "problem"),
    [
        ("rules: [{name: x, when: {risk_above: 5}, action: fail}]", "risk is not calibrated"),
        ("rules: [{name: x, gate: security, with: {fail_under: 80}}]", "has no option 'fail_under'"),
        ("rules: [{name: x, gate: security, with: {format: sarif}}]", "has no option 'format'"),
    ],
)
def test_invalid_policy_exits_two(repo, policy, problem):
    _commit(repo, "app.py", "x = 2\n")
    _policy(repo, policy)
    result = _check(repo, "--format", "json")
    assert result.exit_code == 2
    doc = json.loads(result.stdout)
    assert doc["error"] == "policy_invalid" and problem in doc["message"]


@pytest.mark.parametrize(
    ("returncode", "stdout"),
    [
        (1, "Traceback (most recent call last):\n  ...\nRuntimeError: boom\n"),
        (1, '{"gate": {"passed": true}}'),
        (0, '{"gate": {"passed": false}}'),
        (1, ""),
    ],
)
def test_a_gate_without_a_matching_verdict_is_not_evaluated(repo, monkeypatch, returncode, stdout):
    import subprocess

    from repowise.cli.commands import check_cmd

    real = subprocess.run

    def crashed(argv, **kwargs):
        if "repowise.cli.main" not in argv:
            return real(argv, **kwargs)
        return subprocess.CompletedProcess(argv, returncode, stdout, "RuntimeError: boom\n")

    monkeypatch.setattr(check_cmd.subprocess, "run", crashed)
    _policy(repo, "rules: [{name: sec, gate: security}]")
    _commit(repo, "app.py", "x = 2\n")
    result = _check(repo, "--format", "json")
    assert result.exit_code == 2, result.output
    (row,) = json.loads(result.stdout)["results"]
    assert row["outcome"] == "unknown"


def test_a_gate_that_runs_too_long_is_not_evaluated(repo, monkeypatch):
    import subprocess

    from repowise.cli.commands import check_cmd

    real = subprocess.run

    def slow(argv, **kwargs):
        if "repowise.cli.main" not in argv:
            return real(argv, **kwargs)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(check_cmd.subprocess, "run", slow)
    _policy(repo, "rules: [{name: sec, gate: security, action: warn}]")
    _commit(repo, "app.py", "x = 2\n")
    result = _check(repo, "--format", "json")
    assert result.exit_code == 0
    (row,) = json.loads(result.stdout)["results"]
    assert row["outcome"] == "unknown" and "did not finish" in row["message"]


def test_gate_arguments_scope_doc_drift_and_end_options_before_revspec():
    from repowise.cli.commands.check_cmd import _gate_argv
    from repowise.core.policy import parse_policy

    sec, drift, pinned = parse_policy(
        """\
rules:
  - {name: s, gate: security, with: {baseline: -odd.json}}
  - {name: d, gate: doc_drift}
  - {name: p, gate: doc_drift, with: {since: auto}}
"""
    ).rules
    assert _gate_argv(sec, "-x...HEAD") == [
        "security", "check", "--baseline=-odd.json", "--format", "json", "--", "-x...HEAD"
    ]
    assert _gate_argv(drift, "main...HEAD") == [
        "doc-drift", "--check", "--since=main...HEAD", "--format", "json"
    ]
    assert "--since=auto" in _gate_argv(pinned, "main...HEAD")


# -- rule names that cover nothing --------------------------------------------

NAMED = """\
rules:
  - name: typo
    match: {components: {names: [paymets]}}
    when: {attribution: unknown}
    action: fail
  - name: untouched
    match: {components: {names: [payments]}}
    when: {attribution: unknown}
    action: fail
  - name: no-overlap
    match: {components: {names: [ledger], tags: [pci]}}
    when: {attribution: unknown}
    action: fail
"""


def _evidence(*known, touched=(), reason=None):
    rows = [{"name": n, "criticality": None, "tags": list(tags)} for n, tags in known]
    status = {"status": "unknown", "basis": "unresolved"} if reason else {"status": "ok", "basis": "measured"}
    return {
        "items": [
            {"kind": "components_touched", "status": "ok", "basis": "measured", "details": list(touched)},
            {"kind": "components_known", **status, "details": rows + ([{"reason": reason}] if reason else [])},
        ]
    }


def test_a_component_nobody_has_is_told_from_one_nobody_touched():
    policy = parse_policy(NAMED)
    evidence = _evidence(("payments", ["pci"]), ("ledger", []))
    assert [(r.rule.name, r.outcome, r.message) for r in evaluate(policy, evidence)] == [
        ("typo", "not_applicable", "No component matches this rule."),
        ("untouched", "not_applicable", "No touched component matches this rule."),
        ("no-overlap", "not_applicable", "No component matches this rule."),
    ]
    assert component_matchers(policy, evidence).lines() == [
        "Rule typo, match.names: 'paymets' matches no component. Did you mean 'payments'?",
        "Rule no-overlap, match: 'names and tags' matches no component.",
    ]


def test_a_rule_under_an_earlier_name_still_covers_the_component():
    policy = parse_policy(
        "rules:\n- name: guard\n  match: {components: {names: [SRC]}}\n"
        "  when: {attribution: unknown}\n  action: fail\n"
    )
    row = {"name": "Cart", "former": ["src", "github.com-acme-cart"], "tags": [], "files": ["a.go"]}
    evidence = _evidence(touched=[row])
    known = evidence["items"][1]["details"]
    known += [row, {"name": "web", "former": ["ui"], "tags": []}]
    assert evaluate(policy, evidence)[0].message != "No component matches this rule."
    check = component_matchers(policy, evidence)
    assert check.empty == ()
    assert check.lines() == [
        "Rule guard, match.names: 'src' is now called 'Cart'. "
        "It still covers that. Write the new name."
    ]
    # Two components had it: the rule says neither.
    known[1]["former"] = ["src"]
    assert evaluate(policy, evidence)[0].message == "No component matches this rule."
    # Another has the name now and nothing says which one is meant: the rule covers both.
    known[1] = {"name": "src", "tags": []}
    assert evaluate(policy, evidence)[0].message != "No touched component matches this rule."


def _moved(**stored):
    """`api` was the component in apps/api; the SDK's package has that name now."""
    api = {"name": "api-service", "root": "apps/api", "former": ["api"], "tags": [], **stored}
    sdk = {"name": "api", "root": "libs/internal-sdk", "former": ["internal-sdk"], "tags": []}
    evidence = _evidence(touched=[{**sdk, "files": ["libs/internal-sdk/a.ts"]}])
    evidence["items"][1]["details"] += [api, sdk]
    return evidence


def _guard(name):
    return parse_policy(
        f"rules:\n- name: guard\n  match: {{components: {{names: ['{name}']}}}}\n"
        "  when: {attribution: unknown}\n  action: fail\n"
    )


def test_a_rule_does_not_move_to_the_component_that_took_its_name():
    policy, evidence = _guard("api"), _moved(meant_by=["api"])
    assert evaluate(policy, evidence)[0].message == "No touched component matches this rule."
    [said] = component_matchers(policy, evidence).lines()
    assert "'api' meant 'api-service' (apps/api) before" in said
    assert "or 'libs/internal-sdk' for the other" in said


def test_a_name_that_moved_could_be_either_when_no_snapshot_says():
    policy, evidence = _guard("api"), _moved()
    assert evaluate(policy, evidence)[0].message != "No touched component matches this rule."
    [said] = component_matchers(policy, evidence).lines()
    assert "could be either 'api-service' (apps/api)" in said


def test_every_component_that_had_a_moved_name_is_listed():
    policy, evidence = _guard("api"), _moved()
    also = {"name": "ee-api", "root": "enterprise/api", "former": ["api"], "tags": []}
    evidence["items"][1]["details"].append(also)
    [said] = component_matchers(policy, evidence).lines()
    assert "could be either 'api-service' (apps/api), 'ee-api' (enterprise/api)" in said
    assert "It covers all of them until you write which one." in said


@pytest.mark.parametrize("touched", ["api-service", "api"])
def test_a_policy_reads_a_name_that_could_be_either_strictly(touched):
    def outcome(selectors, **stored):
        evidence = _moved(**stored)
        known = evidence["items"][1]["details"]
        row = next(r for r in known if r["name"] == touched)
        evidence["items"][0]["details"][:] = [{**row, "files": ["a.ts"]}]
        policy = parse_policy(
            f"rules:\n- name: guard\n  {selectors}\n"
            "  when: {attribution: unknown}\n  action: fail\n"
        )
        [result] = evaluate(policy, evidence)
        lines = component_matchers(policy, evidence).lines()
        return result.message != "No touched component matches this rule.", lines

    applies, [said] = outcome("match: {components: {names: [api]}}")
    assert applies
    assert "It covers both until" in said
    applies, [said] = outcome("exclude: {components: {names: [api]}}")
    assert applies
    assert "It covers neither until" in said
    # A snapshot that says which one it meant settles it.
    applies, _ = outcome("exclude: {components: {names: [api]}}", meant_by=["api"])
    assert applies == (touched == "api")


def test_a_rule_warns_when_a_catalog_entry_could_be_either():
    policy, evidence = _guard("api"), _moved()
    renaming = {"was": [["api-service", "apps/api"]], "now": ["internal-sdk"], "covers": "current"}
    evidence["items"][1]["details"][-1].update(declared=True, renaming=renaming)
    [said] = component_matchers(policy, evidence).lines()
    assert "could be either 'api-service' (apps/api)" in said


def test_a_folder_names_one_component():
    policy, evidence = _guard("libs/internal-sdk"), _moved(meant_by=["api"])
    assert evaluate(policy, evidence)[0].message != "No touched component matches this rule."
    assert component_matchers(policy, evidence).lines() == []


def test_components_that_were_not_loaded_make_no_name_missing():
    evidence = _evidence(("ledger", []), reason="no index")
    check = component_matchers(parse_policy(NAMED), evidence)
    assert (check.empty, check.not_checked) == ((), "no index")
    assert {r.message for r in evaluate(parse_policy(NAMED), evidence)} == {
        "No touched component matches this rule."
    }


def test_the_command_warns_and_keeps_its_exit_code(repo, monkeypatch):
    _agent_change(repo)
    _policy(repo, NAMED)
    # No index: only what the catalog declares is known, so no name is called missing.
    result = _check(repo)
    assert result.exit_code == 0, result.output
    assert "matches a component: no index" in " ".join(result.output.split())

    from repowise.cli.commands import check_cmd

    known = _evidence(("payments", ["pci"]), ("ledger", []))
    monkeypatch.setattr(check_cmd, "_gather", lambda *_: known)
    result = _check(repo, "--format", "json")
    assert result.exit_code == 0
    doc = json.loads(result.stdout)
    assert [one["matcher"] for one in doc["empty_matchers"]] == ["paymets", "names and tags"]
    assert "Did you mean 'payments'?" in " ".join(result.stderr.split())


def test_a_whole_selector_is_judged_beside_a_value_nobody_has():
    text = """\
rules:
  - name: r
    match: {components: {names: [ledger, nope], tags: [pci]}}
    when: {attribution: agent}
    action: warn
"""
    evidence = _evidence(("payments", ["pci"]), ("ledger", []))
    empty = component_matchers(parse_policy(text), evidence).empty
    assert [one.text for one in empty] == ["nope", "names and tags"]


@pytest.mark.parametrize(
    ("catalog", "known"),
    [
        (CATALOG.replace("lifecycle: production, ", ""), "ok"),  # loaded, with an error
        (CATALOG.replace("v1alpha1", "v9"), "unknown"),
        ("a: [", "unknown"),
    ],
)
def test_only_a_component_that_did_not_load_leaves_the_names_unknown(tmp_path, catalog, known):
    (tmp_path / "catalog-info.yaml").write_text(catalog, encoding="utf-8")
    read = read_catalog(tmp_path)
    assert _known_components(read.components, read, None)["status"] == known
