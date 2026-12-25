#!/usr/bin/env bash
# Runs the Repowise CI gates on Azure Pipelines, Bitbucket Pipelines, Jenkins or
# any CI with bash, git and Python. The templates beside it call it; commit a
# copy into your repository so the build reads nothing from the internet.
#
# Every selected gate runs even when an earlier one fails, and each prints its
# markdown report to the log. Then, with a token, one comment summarizing
# every gate goes on the pull request (an Azure Repos thread or a Bitbucket
# comment), edited in place on later builds. With a .repowise/policies.yaml,
# `repowise check` also runs and writes JUnit XML to test-results/ for the CI's
# test tab. Exit codes follow the gates: 1 when any failed, 2 when any could
# not evaluate (and none failed), 0 otherwise.
#
# Variables (all optional):
#   REPOWISE_VERSION                 Version the templates install; empty installs the latest.
#   REPOWISE_CHECKS                  Gates to run, separated by spaces or commas:
#                                    coverage, doc-drift, security, health, risk.
#                                    Default: doc-drift security.
#   REPOWISE_TARGET_BRANCH           The branch the change merges into. Read from the
#                                    CI when unset.
#   REPOWISE_COVERAGE_REPORT         Coverage reports, space separated (globs expanded by
#                                    Repowise), each optionally path=prefix.
#   REPOWISE_COVERAGE_FAIL_UNDER     Minimum patch coverage percent.
#   REPOWISE_COVERAGE_MIN_COVERABLE_LINES
#                                    Fewer changed executable lines than this never fail.
#   REPOWISE_COVERAGE_FAIL_UNDER_RISKY
#                                    Minimum patch coverage percent over risky files only.
#   REPOWISE_COVERAGE_FAIL_UNDER_BRANCHES
#                                    Minimum percent of branches taken on changed lines.
#   REPOWISE_COVERAGE_BASE_REPORT    Coverage reports measured at the change's base, space
#                                    separated like REPOWISE_COVERAGE_REPORT.
#   REPOWISE_COVERAGE_MAX_DROP       Most project coverage may fall from the base, in points.
#   REPOWISE_DOC_DRIFT_BASELINE      Committed doc-drift baseline file.
#   REPOWISE_SECURITY_BASELINE       Committed security baseline file.
#   REPOWISE_SECURITY_FAIL_ON        Lowest severity that fails: high (default), med, low.
#   REPOWISE_HEALTH_FAIL_ON          introduced (default) or worsened.
#   REPOWISE_HEALTH_FAIL_AT          medium, high (default) or critical.
#   REPOWISE_RISK_FAIL_ABOVE_PERCENTILE
#                                    Fail when the change ranks above this percentile of
#                                    recent commits by size. Unset reports the rank only.
#   REPOWISE_POLICIES                Policy file for `repowise check`
#                                    (default .repowise/policies.yaml).
#   SYSTEM_ACCESSTOKEN or REPOWISE_AZURE_TOKEN
#                                    Posts the Azure Repos pull-request thread.
#   REPOWISE_BITBUCKET_TOKEN         Posts the Bitbucket pull-request comment.

set -u
set -f # nothing here wants filename globbing: Repowise expands report globs itself

names=$(tr -s ', \t\r\n' ' ' <<<"${REPOWISE_CHECKS-doc-drift security}")
policies=${REPOWISE_POLICIES:-.repowise/policies.yaml}
if [[ -n "${REPOWISE_POLICIES:-}" && ! -f "$policies" ]]; then
  echo "REPOWISE_POLICIES names $policies, which does not exist." >&2
  exit 2
fi
rm -f test-results/repowise-check.xml # never publish an earlier build's results
if [[ -z "${names// /}" && ! -f "$policies" ]]; then
  echo "No check selected and no $policies; set REPOWISE_CHECKS to coverage, doc-drift, security, health or risk." >&2
  exit 2
fi
for name in $names; do
  case "$name" in
    coverage | doc-drift | security | health | risk) ;;
    *) echo "Unknown check '$name'; use coverage, doc-drift, security, health or risk." >&2; exit 2 ;;
  esac
done

# The branch the change merges into, from the CI that runs this.
target=${REPOWISE_TARGET_BRANCH:-${SYSTEM_PULLREQUEST_TARGETBRANCHNAME:-${SYSTEM_PULLREQUEST_TARGETBRANCH:-${BITBUCKET_PR_DESTINATION_BRANCH:-${CHANGE_TARGET:-}}}}}
target=${target#refs/heads/}
base=()
if [[ -n "$target" ]]; then
  # The gates diff against the target branch, which a pull-request clone can lack.
  if [[ "$(git rev-parse --is-shallow-repository)" == "true" ]]; then
    git fetch --quiet --no-tags --unshallow origin || true
  fi
  git fetch --quiet --no-tags origin "+refs/heads/$target:refs/remotes/origin/$target" ||
    echo "Could not fetch origin/$target; the gates use the copy already in the clone, if any." >&2
  base=("origin/$target...HEAD")
fi

export REPOWISE_GATE_SUMMARY_DIR=${REPOWISE_GATE_SUMMARY_DIR:-repowise-summary}
mkdir -p "$REPOWISE_GATE_SUMMARY_DIR"
failed=0
broken=0
ran=()

# run NAME ARGS...: one gate, its markdown report printed and kept, its exit code recorded.
run() {
  local name=$1
  shift
  echo "=== repowise $name"
  rm -f "$REPOWISE_GATE_SUMMARY_DIR/$name.json" # never read an earlier build's row
  repowise "$@" --format markdown >"repowise-$name.md"
  local code=$?
  cat "repowise-$name.md"
  ran+=(--gate "$name=$code")
  case "$code" in
    0) ;;
    1) failed=1 ;;
    *) broken=1 ;;
  esac
}

for name in $names; do
  case "$name" in
    coverage)
      args=(coverage check ${base[@]+"${base[@]}"})
      for report in ${REPOWISE_COVERAGE_REPORT:-}; do args+=(--report "$report"); done
      for report in ${REPOWISE_COVERAGE_BASE_REPORT:-}; do args+=(--base-report "$report"); done
      [[ -n "${REPOWISE_COVERAGE_FAIL_UNDER:-}" ]] && args+=(--fail-under "$REPOWISE_COVERAGE_FAIL_UNDER")
      [[ -n "${REPOWISE_COVERAGE_MIN_COVERABLE_LINES:-}" ]] && args+=(--min-coverable-lines "$REPOWISE_COVERAGE_MIN_COVERABLE_LINES")
      [[ -n "${REPOWISE_COVERAGE_FAIL_UNDER_RISKY:-}" ]] && args+=(--fail-under-risky "$REPOWISE_COVERAGE_FAIL_UNDER_RISKY")
      [[ -n "${REPOWISE_COVERAGE_FAIL_UNDER_BRANCHES:-}" ]] && args+=(--fail-under-branches "$REPOWISE_COVERAGE_FAIL_UNDER_BRANCHES")
      [[ -n "${REPOWISE_COVERAGE_MAX_DROP:-}" ]] && args+=(--max-drop "$REPOWISE_COVERAGE_MAX_DROP")
      run coverage "${args[@]}" ;;
    doc-drift)
      args=(doc-drift --check)
      [[ -n "${REPOWISE_DOC_DRIFT_BASELINE:-}" ]] && args+=(--baseline "$REPOWISE_DOC_DRIFT_BASELINE")
      run doc-drift "${args[@]}" ;;
    security)
      args=(security check ${base[@]+"${base[@]}"} --fail-on "${REPOWISE_SECURITY_FAIL_ON:-high}")
      [[ -n "${REPOWISE_SECURITY_BASELINE:-}" ]] && args+=(--baseline "$REPOWISE_SECURITY_BASELINE")
      run security "${args[@]}" ;;
    health)
      run health health check ${base[@]+"${base[@]}"} \
        --fail-on "${REPOWISE_HEALTH_FAIL_ON:-introduced}" --fail-at "${REPOWISE_HEALTH_FAIL_AT:-high}" ;;
    risk)
      args=(risk ${base[@]+"${base[@]}"})
      [[ -n "${REPOWISE_RISK_FAIL_ABOVE_PERCENTILE:-}" ]] && args+=(--fail-above-percentile "$REPOWISE_RISK_FAIL_ABOVE_PERCENTILE")
      run risk "${args[@]}" ;;
  esac
done

if [[ -f "$policies" ]]; then
  echo "=== repowise check"
  mkdir -p test-results
  repowise check ${base[@]+"${base[@]}"} --policies "$policies" --junit-file test-results/repowise-check.xml
  case "$?" in
    0) ;;
    1) failed=1 ;;
    *) broken=1 ;;
  esac
fi

# One comment on the pull request when a token is there to post it. Posting
# never changes the exit code.
post=()
[[ -n "${SYSTEM_ACCESSTOKEN:-}${REPOWISE_AZURE_TOKEN:-}" ]] && post+=(--azure-thread)
[[ -n "${REPOWISE_BITBUCKET_TOKEN:-}" ]] && post+=(--bitbucket-comment)
if ((${#ran[@]})); then
  repowise ci-summary "$REPOWISE_GATE_SUMMARY_DIR" "${ran[@]}" ${post[@]+"${post[@]}"}
fi

if ((failed)); then
  exit 1
fi
if ((broken)); then
  exit 2
fi
exit 0
