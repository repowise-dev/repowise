"""The Azure Pipelines, Bitbucket Pipelines and Jenkins templates, the gate
script they share, and the starter policy pack.

The script runs here against a stand-in ``repowise`` (from test_ci_action) to
pin its exit codes, the commands it builds and when it posts a comment.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.unit import test_ci_action

_bash = test_ci_action._bash
#: The stand-in ``repowise`` the Action's tests use, as a fixture here too.
fake_repowise = test_ci_action.fake_repowise

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ci" / "repowise-gates.sh"
AZURE = ROOT / "ci" / "azure" / "repowise.azure-pipelines.yml"
BITBUCKET = ROOT / "ci" / "bitbucket" / "bitbucket-pipelines.yml"
JENKINS = ROOT / "ci" / "jenkins" / "Jenkinsfile"
POLICIES = ROOT / "ci" / "policies" / "quality-gate.yaml"
JUNIT = "test-results/repowise-check.xml"


def _run(tmp_path: Path, bin_dir: Path, policies: str | None = None, **env: str):
    bash = _bash()
    if bash is None:
        pytest.skip("bash is not available")
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    if policies is not None:
        (repo / ".repowise").mkdir(exist_ok=True)
        (repo / ".repowise" / "policies.yaml").write_text(policies, encoding="utf-8")
    log = tmp_path / "log"
    ci = re.compile(r"^(SYSTEM_|BITBUCKET_|CHANGE_|REPOWISE_|BUILD_)")
    full = {k: v for k, v in os.environ.items() if not ci.match(k)}
    full |= {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "FAKE_LOG": str(log), **env}
    proc = subprocess.run([bash, str(SCRIPT)], cwd=repo, env=full, capture_output=True, text=True)
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return proc.returncode, calls


def test_by_default_doc_drift_and_security_run_and_are_summarized(tmp_path, fake_repowise) -> None:
    code, calls = _run(tmp_path, fake_repowise)
    assert code == 0
    assert calls == [
        "doc-drift --check --format markdown",
        "security check --fail-on high --format markdown",
        "ci-summary repowise-summary --gate doc-drift=0 --gate security=0",
    ]


def test_every_gate_runs_and_a_failure_outranks_a_setup_error(tmp_path, fake_repowise) -> None:
    code, calls = _run(
        tmp_path,
        fake_repowise,
        REPOWISE_CHECKS="coverage,doc-drift security health risk",
        FAKE_COVERAGE="2",
        FAKE_HEALTH="1",
    )
    assert code == 1
    assert calls[-1] == (
        "ci-summary repowise-summary --gate coverage=2 --gate doc-drift=0 "
        "--gate security=0 --gate health=1 --gate risk=0"
    )


def test_a_setup_error_alone_exits_two_and_an_unknown_gate_runs_nothing(
    tmp_path, fake_repowise
) -> None:
    assert _run(tmp_path, fake_repowise, FAKE_SECURITY="2")[0] == 2
    (tmp_path / "log").unlink()
    code, calls = _run(tmp_path, fake_repowise, REPOWISE_CHECKS="security lint")
    assert (code, calls) == (2, [])
    code, calls = _run(tmp_path, fake_repowise, REPOWISE_CHECKS="")
    assert (code, calls) == (2, [])
    # A policy file alone is enough.
    code, calls = _run(
        tmp_path, fake_repowise, policies="version: 1\nrules: []\n", REPOWISE_CHECKS=""
    )
    assert code == 0 and calls == [f"check --policies .repowise/policies.yaml --junit-file {JUNIT}"]


def test_the_target_branch_from_each_ci_scopes_the_change(tmp_path, fake_repowise) -> None:
    for env in (
        {"SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/release"},
        {"BITBUCKET_PR_DESTINATION_BRANCH": "release"},
        {"CHANGE_TARGET": "release"},
        {"REPOWISE_TARGET_BRANCH": "release"},
    ):
        _, calls = _run(tmp_path, fake_repowise, **env)
        assert "security check origin/release...HEAD --fail-on high --format markdown" in calls
        (tmp_path / "log").unlink()


def test_settings_reach_the_commands(tmp_path, fake_repowise) -> None:
    _, calls = _run(
        tmp_path,
        fake_repowise,
        REPOWISE_CHECKS="coverage doc-drift security health risk",
        REPOWISE_COVERAGE_REPORT="web/lcov.info=web artifacts/**/lcov.info",
        REPOWISE_COVERAGE_FAIL_UNDER="80",
        REPOWISE_COVERAGE_BASE_REPORT="base/lcov.info",
        REPOWISE_COVERAGE_MAX_DROP="0.5",
        REPOWISE_DOC_DRIFT_BASELINE=".drift.json",
        REPOWISE_SECURITY_FAIL_ON="med",
        REPOWISE_SECURITY_BASELINE=".sec.json",
        REPOWISE_HEALTH_FAIL_ON="worsened",
        REPOWISE_HEALTH_FAIL_AT="medium",
        REPOWISE_RISK_FAIL_ABOVE_PERCENTILE="95",
    )
    assert calls[:5] == [
        "coverage check --report web/lcov.info=web --report artifacts/**/lcov.info "
        "--base-report base/lcov.info --fail-under 80 --max-drop 0.5 --format markdown",
        "doc-drift --check --baseline .drift.json --format markdown",
        "security check --fail-on med --baseline .sec.json --format markdown",
        "health check --fail-on worsened --fail-at medium --format markdown",
        "risk --fail-above-percentile 95 --format markdown",
    ]


@pytest.mark.parametrize(
    ("env", "flags"),
    [
        ({"SYSTEM_ACCESSTOKEN": "t"}, " --azure-thread"),
        ({"REPOWISE_AZURE_TOKEN": "t"}, " --azure-thread"),
        ({"REPOWISE_BITBUCKET_TOKEN": "t"}, " --bitbucket-comment"),
        ({}, ""),
    ],
)
def test_a_token_turns_on_the_pull_request_comment(tmp_path, fake_repowise, env, flags) -> None:
    _, calls = _run(tmp_path, fake_repowise, REPOWISE_CHECKS="security", **env)
    assert calls[-1] == f"ci-summary repowise-summary --gate security=0{flags}"


def test_an_earlier_builds_gate_row_is_removed_before_the_gate_runs(
    tmp_path, fake_repowise
) -> None:
    rows = tmp_path / "repo" / "repowise-summary"
    rows.mkdir(parents=True)
    (rows / "security.json").write_text("{}", encoding="utf-8")
    (rows / "keep.txt").write_text("", encoding="utf-8")
    _run(tmp_path, fake_repowise, REPOWISE_CHECKS="security")
    assert not (rows / "security.json").exists() and (rows / "keep.txt").exists()


def test_a_named_policy_file_that_is_missing_is_a_setup_error(tmp_path, fake_repowise) -> None:
    code, calls = _run(tmp_path, fake_repowise, REPOWISE_POLICIES="policy.yaml")
    assert (code, calls) == (2, [])


def test_a_gate_list_is_never_globbed(tmp_path, fake_repowise) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "risk").write_text("", encoding="utf-8")
    code, calls = _run(tmp_path, fake_repowise, REPOWISE_CHECKS="ris[k]")
    assert (code, calls) == (2, [])


def test_a_policy_file_adds_repowise_check_with_junit(tmp_path, fake_repowise) -> None:
    code, calls = _run(tmp_path, fake_repowise, policies="version: 1\nrules: []\n")
    assert code == 0
    assert f"check --policies .repowise/policies.yaml --junit-file {JUNIT}" in calls


# -- the templates ------------------------------------------------------------------


def test_the_azure_template_runs_the_script_and_publishes_the_junit_file() -> None:
    doc = yaml.safe_load(AZURE.read_text(encoding="utf-8"))
    assert {p["name"] for p in doc["parameters"]} == {"checks", "version"}
    checkout, install, gates, publish = doc["steps"]
    assert checkout["fetchDepth"] == 0
    assert 'pip" install' in install["bash"] and "PIP_INDEX_URL" not in install["bash"]
    assert gates["env"]["SYSTEM_ACCESSTOKEN"] == "$(System.AccessToken)"
    assert publish["task"] == "PublishTestResults@2"
    assert publish["inputs"]["testResultsFiles"] == JUNIT
    assert publish["condition"] == "succeededOrFailed()"


def test_the_bitbucket_template_runs_on_pull_requests_with_full_history() -> None:
    doc = yaml.safe_load(BITBUCKET.read_text(encoding="utf-8"))
    assert doc["clone"]["depth"] == "full"
    (step,) = doc["pipelines"]["pull-requests"]["**"]
    script = step["step"]["script"]
    assert "pip install" in script[0] and script[1] == "bash ci/repowise-gates.sh"


def test_the_jenkinsfile_runs_the_script_and_keeps_the_junit_file() -> None:
    text = JENKINS.read_text(encoding="utf-8")
    assert "bash ci/repowise-gates.sh" in text
    assert f"testResults: '{JUNIT}'" in text
    assert "variable: 'REPOWISE_BITBUCKET_TOKEN'" in text


def test_every_template_names_the_junit_file_the_script_writes() -> None:
    assert f"--junit-file {JUNIT}" in SCRIPT.read_text(encoding="utf-8")


def test_nothing_is_fetched_from_the_internet_but_the_package() -> None:
    for path in (SCRIPT, AZURE, BITBUCKET, JENKINS):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\b(curl|wget|Invoke-WebRequest)\b|https?://", text), path


# -- the policy pack --------------------------------------------------------------


@pytest.mark.parametrize("uncomment", [False, True])
def test_the_policy_pack_is_valid_with_and_without_coverage(tmp_path, uncomment) -> None:
    from repowise.cli.commands.check_cmd import _check_gate_options
    from repowise.core.policy import load_policy

    text = POLICIES.read_text(encoding="utf-8")
    if uncomment:
        text = re.sub(r"^  # (- name|  )", r"  \1", text, flags=re.M)
    (tmp_path / "policies.yaml").write_text(text, encoding="utf-8")
    policy = load_policy(tmp_path, str(tmp_path / "policies.yaml"))
    _check_gate_options(policy)
    gates = {rule.gate for rule in policy.rules}
    assert gates == (
        {"security", "health", "doc_drift", "coverage"}
        if uncomment
        else {"security", "health", "doc_drift"}
    )
