# Security signals

Use this page to find places in your code worth a security read, to scan git
history for leaked credentials, and to gate pull requests on what a change adds.
Repowise records security signals while it indexes: matches from a registry of
26 kinds of risky code and credentials, plus a scan for security-relevant symbol names.

It works as a pattern registry. It marks places to read, without taint analysis,
framework models or dependency lookup, so run a SAST tool and a dedicated secret
scanner alongside it. It needs no LLM key and no network. Working-tree signals
cost a regex pass during indexing, and the CI check needs only git.

## Quick start

```bash
repowise init                                  # working-tree signals populate during indexing
repowise security scan --history               # walk every revision for leaked secrets
repowise security scan --history --since v1.0.0 --to HEAD
repowise security check origin/main...HEAD     # CI gate on what a change adds
```

`scan --history` stores what it finds and prints counts:

```
  Commits scanned: 412
  Blobs scanned:   2318
  Files scanned:   1604
  Findings stored: 8
  By severity:     high=6, low=2
  By kind:         aws_access_key=1, hardcoded_password=2, hardcoded_secret=5
```

From an agent, `get_risk(targets=["src/api/"])` includes a `security_signals`
block, without the informational `security_sensitive_symbol` rows. In the
dashboard, findings are on the Security tab of the Code Health page, and over REST
at `GET /api/repos/{repo_id}/security`.

## Reading the results

### What the registry catches

26 pattern kinds plus the symbol-name scan: 27 kinds in all, in three
severities. Nothing is scored or ranked. `security_sensitive_symbol` is
informational: it marks where security code lives, not a problem.

Severity is fixed per kind, with a few exceptions. A finding in test, docs or
sample material (decided by the file's code origin, or a test-like directory
such as `tests/`, `fixtures/` or `examples/`) is recorded at `low` for the
heuristic secret kinds and every code kind. A provider key format
(`aws_access_key`, `github_token`, `stripe_key` and the other vendor shapes)
in a test, docs page or sample (by code origin alone) is `med`: listed, but
below the default gate, unless it is a Stripe test-mode key, which is `low`
everywhere. Elsewhere it keeps its severity. A keyword secret
(`hardcoded_password`, `hardcoded_secret`) in vendored or generated code, a data
folder, or a JSON, JSONL, NDJSON, CSV, TSV or `.txt` file is `low`, and so are the other
heuristic kinds in vendored or generated code. A non-secret finding in a script, tool,
build file, benchmark or migration is `low` too, and so is an `exec_call` whose
command is written out in full. A `google_api_key` in an app's client
config or client code (a Firebase config, mobile or page source, a Maps
JavaScript URL) is `low`, because such a key ships to every user of the app by
design. Restrict it by app or referrer rather than rotating it. Other public
client keys are `low` too (PostHog `phc_`, publishable Stripe `pk_`, a Supabase
anon key, a reCAPTCHA site key), as is a Stripe test-mode key. The full list
of exceptions is in
[architecture/security.md](../architecture/security.md#severity-exceptions).

| Kind | Severity | Matches |
|------|----------|---------|
| `eval_call` | high | `eval(...)`. In compiled languages only a free or namespace-qualified call, in Java, Kotlin and Scala only a script engine's |
| `exec_call` | high | `exec(...)`, the Python builtin, or a `child_process` `exec`/`execSync`. In Java and C#, a shell started with a command built from a value |
| `pickle_loads` | high | `pickle.loads` |
| `subprocess_shell_true` | high | `subprocess.*` with `shell=True` |
| `os_system` | high | `os.system` |
| `hardcoded_password` | high | a quoted literal assigned to a name containing `password`, any case |
| `hardcoded_secret` | high | the same for `api_key`, `apikey`, `secret`, `token`, `access_key` |
| `aws_access_key` | high | `AKIA`/`ASIA` + 16 chars, any variable name |
| `github_token` | high | `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_`/`github_pat_` tokens |
| `slack_token` | high | `xoxb-`, `xoxa-`, `xoxp-`, `xoxr-`, `xoxs-` tokens |
| `google_api_key` | high | `AIza` + 35 chars |
| `stripe_key` | high | `sk_` or `rk_` then `live_`/`test_`/`prod_`. A test-mode `sk_test_`/`rk_test_` key is `low`. Publishable `pk_` keys do not fire |
| `gitlab_token` | high | `glpat-` and the other GitLab token prefixes, and runner registration tokens |
| `azure_devops_pat` | high | the 84-char Azure DevOps PAT |
| `git_url_credentials` | high | a password in a git remote URL (`https://user:password@host/repo`) |
| `private_key_pem` | high | a `-----BEGIN ... PRIVATE KEY-----` header followed by a key body |
| `public_env_secret` | high | `API_KEY`/`SECRET`/`TOKEN`/`PASSWORD` behind `NEXT_PUBLIC_` or `VITE_` |
| `new_function_call` | high | `new Function(...)`, outside Python, the compiled and the JVM languages |
| `fstring_sql` | med | a Python f-string query that interpolates a value (`WHERE id = {uid}`) |
| `concat_sql` | med | `.execute("SELECT ... +`. In Java and C#, SQL text with a value built into it, by concatenation, interpolation or a format string |
| `template_literal_sql` | med | a JS/TS template literal with `SELECT`+`FROM` or `UPDATE`+`SET` and an interpolation |
| `tls_verify_false` | med | `verify=False` passed to an HTTP client call. In Java and C#, a certificate or host name check that accepts everything |
| `unsafe_deserialization` | med | Java `ObjectInputStream`, or .NET `BinaryFormatter` and its kin, with no filter on the types |
| `reject_unauthorized_false` | med | `rejectUnauthorized: false` |
| `unsafe_inner_html` | med | `__html:` (React's `dangerouslySetInnerHTML`) assigned a non-literal |
| `weak_hash` | low | MD5 or SHA-1 in use in code. A call passing `usedforsecurity=False` does not fire |
| `security_sensitive_symbol` | low | a symbol named `auth`, `password`, `jwt` or `crypto` |

Per-kind match details: [architecture/security.md](../architecture/security.md#per-kind-match-details).

The eleven secret kinds are `hardcoded_password`, `hardcoded_secret`,
`git_url_credentials` and the eight vendor shapes (AWS, GitHub, GitLab, Azure
DevOps, Slack, Google, Stripe, PEM). History mode and the in-change commit scan
report only these by default.

### What fires and what does not

Python `eval` and `exec` are found from the AST. Most other kinds match over
source with comments and strings masked out, so text describing a call does not
fire. Vendor key shapes match anywhere, comments included, because a real key in
a comment is still a leak. Prose, generated and vendored files are scanned for the secret
kinds only, and placeholder values (`<your key>`, `changeme`, `${}`) are skipped.
So are values that name a setting, a message or a format
(`"invalidPasswordMessage"`, `"db.password"`, a URN).
The full rules per kind are in
[architecture/security.md](../architecture/security.md#matching-rules).

### Working tree versus history

The working-tree scan runs during `repowise init` and `repowise update`. Rows
have an empty `commit_sha`. `repowise security scan` without `--history` only
prints a hint, since indexing already did this.

The history scan runs on `repowise security scan --history` and walks every
tracked revision. Rows carry the SHA and author date of the commit that
introduced the match. This finds a credential committed in March and removed in
April, absent from HEAD but present in every clone. By default it reports only
the secret kinds, because a committed secret stays valid until rotated while a
removed `eval` is just history. `--all-patterns` adds the code kinds, with a lot
more volume.

Both write the `security_findings` table, unique on file, kind, line and
commit, so re-running is idempotent.

### Line verification

A stored line number goes stale as the file moves on, so each served finding is
re-checked against the live file using its stored snippet:

| `line_verified` | `line_number` | Meaning |
|---|---|---|
| `true` | a line | The snippet is on that line (possibly after correction) |
| `false` | a line | The snippet occurs more than once; the line is a guess |
| `false` | `null` | The snippet is gone; the finding is stale |

When the file cannot be read, the stored line is returned unverified.

Snippets are stored trimmed to 120 characters with every credential value
masked to its first four characters and `****`. The raw value is never stored.
No surface shows a credential's snippet. The REST route, `get_risk` and every
`check` format give its kind and location only.

### A suggested reading order

1. Secret kinds from history mode. Rotate first, then clean history.
2. High working-tree kinds, as places to read. The layer found a call; you
   decide whether it is reachable.
3. `security_sensitive_symbol`, as a map of where auth and crypto code lives.
4. Low findings last. `weak_hash` cannot tell a checksum from a password hash.

A low finding count means the registry did not match. On most repos, in most
languages, that is all it means.

## Tuning and suppressing

### Silencing one finding: `repowise-security-ignore`

Put `repowise-security-ignore` on any line of the finding in any comment
syntax, or on the line that closes its statement (`)  # repowise-security-ignore`
after a call a formatter split over lines). `repowise-security-ignore: aws_access_key`
silences only the kinds it lists. Where a trailing comment cannot go, such as
inside a multi-line string, put `repowise-security-ignore-next-line` on the
line above. There is no whole-file form. A silenced finding never fails
the gate and is still reported there as suppressed. The scan that indexing
stores leaves it out, so it does not reach the dashboard, `get_risk` or REST.
Exact rules are in the [CLI reference](../reference/CLI_REFERENCE.md#repowise-security-check-revspec).

The scanner also honours other scanners' comments on the finding's line:
`# pragma: allowlist secret` (or `# pragma: allowlist nextline secret` on the
line above), `gitleaks:allow`, `trufflehog:ignore`, `nosec` and
`noqa: S105`/`S106`/`S107`. These silence secret findings everywhere, the
stored scan included, and do not count as suppressed in the gate
([details](../architecture/security.md#other-scanners-markers-and-gitleakstoml)).

### Dismissing a finding with a reason: `repowise security dismiss`

A dismissal records why a finding is acceptable, who said so, when, and until
when. It lives in `.repowise/security-dismissals.yaml`, committed with the code,
so every dismissal shows up in the pull request diff and in git history.

```bash
repowise security dismiss c4e2a810 --reason false_positive --note "Input is a constant table."
repowise security dismiss 3f9c0b1e --reason revoked --note "Rotated at the provider on 2026-12-10."
repowise security dismiss --paths "examples/**" --kinds sql_fstring \
  --reason accepted_risk --note "Sample apps, not shipped." --expires 180d
```

The id is the one `security check` prints next to each finding. Four reasons:

| Reason | Use it when | Rules |
|---|---|---|
| `false_positive` | It is not a real issue | Allowed for every kind |
| `test_fixture` | It is deliberate in a test, sample or fixture that never ships | Not for a provider key |
| `accepted_risk` | It is real and accepted for now | Needs `--expires`, at most a year out. Not for a provider key |
| `revoked` | The secret was rotated at its provider and stays only in git history | Secrets only |

A high finding needs a `--note`. A provider key format (AWS, GitHub, Slack,
Google, Stripe, GitLab, Azure DevOps) is dismissed one finding at a time, as
`false_positive` or `revoked`. `--paths` with `--kinds` dismisses those kinds
under a glob, for a sample folder.

A dismissed finding never fails the gate or enters a baseline. Every format
lists it with its reason, note, author and expiry, and SARIF marks it an
`external` suppression with that justification. The stored scan leaves it out
from the file's next scan, so the dashboard and `get_risk` reach a clear state.

Expiry is read every run. From the day after `expires`, the entry stops
applying, the finding fails again with a line saying which dismissal expired,
and `security check` prints how many entries expired.
`repowise security dismissals check` exits 1 on any expired entry, for a
scheduled CI job, and `repowise security dismissals prune` removes them.
`repowise security dismissals` lists every entry with its state.

Run by a coding agent, `dismiss` writes a proposal (`proposed_by: agent:<name>`)
that silences nothing until a person runs
`repowise security dismissals confirm <id>`. The file is plain text in the
repository, so the review of its diff is what approves a dismissal. To require
a second reviewer for every dismissal, add the file to `CODEOWNERS`.

### A repository's `.gitleaks.toml`

A path the root `.gitleaks.toml` allowlists (its `[allowlist]` and
`[[allowlists]]` `paths`, plus gitleaks' defaults under `useDefault = true`)
has no secret findings in the stored scan, the history scan or the gate. Rules
scoped by `targetRules` or `condition = "AND"` are not applied.

### Baselines

`--write-baseline FILE` records the change's findings in a committed JSON file
and exits 0. `--baseline FILE` accepts what it lists, so only new findings fail.
An entry survives line shifts, and a new vendor-shaped key on an identical line
is still a new finding
([how entries are keyed](../architecture/security.md#baseline-keys)). Writing
to an existing baseline adds entries. Remove one by deleting it. `sarif` marks
accepted findings suppressed, and `gitlab` leaves them out.

### Turning a kind off: `security.ignore_kinds`

List built-in kinds under `security.ignore_kinds` in `.repowise/config.yaml` to
stop them gating, for example `ignore_kinds: [template_literal_sql]` in a
codebase whose queries all go through a tagged SQL template. The findings are
still listed as suppressed, with the reason "turned off in config", so a report
shows what the switch hides. As with a marker, the scan indexing stores leaves
them out. An unknown kind stops the check with exit 2 and names the valid
kinds. See
[the `security:` block](../reference/CONFIG.md#the-security-block).

### Custom patterns: `security.patterns`

Add your own secret shapes under `security.patterns` in `.repowise/config.yaml`
as a name, a regex and a severity. Each becomes the secret kind
`custom:<name>`, scanned and masked like the built-in ones. An invalid pattern
stops the check with exit 2. See
[the `security:` block](../reference/CONFIG.md#the-security-block).

### Before a commit: `--staged`

`repowise security check --staged` checks the staged lines, read from the
index. `repowise hook install --security` runs it as a pre-commit hook that
blocks a commit on a finding at or above `high`. Skip it once with
`git commit --no-verify`. See
[`repowise hook install`](../reference/CLI_REFERENCE.md#repowise-hook-install).

## In CI: `repowise security check`

The PR surface. It needs git only: no index, no database, no API key, and it
stores nothing.

```bash
repowise security check origin/main...HEAD
repowise security check --fail-on med --format github
repowise security check --format sarif > security.sarif
```

It judges what the change adds:

- At the head, every touched file is scanned, and a finding counts only
  when a line it spans was added or edited. In documentation files only the
  secret kinds count.
- Inside the change, every non-merge commit in the range is scanned for the
  secret kinds. A key added in one commit and deleted in the next is reported
  with the commit that added it.

`--fail-on` sets the lowest failing severity (`high` by default, then `med`,
`low`). Findings in test paths are `low`, and a provider key format in a
test is `med`, so under the default they warn without failing. Exit codes: `0` passed, `1` failed, `2` could not evaluate
(not a git repo, unknown revision, missing merge-base or commits in a shallow
clone, unreadable baseline). A git error is never read as a clean change.

Every format shows a secret by kind and location only, never a snippet:
`table`, `json`, `markdown`, `github` (annotations plus job summary), `sarif`,
`gitlab` (Code Quality) and the baseline file.
In the Code Quality report a failing finding is `critical` when high and
`major` otherwise; one below `--fail-on` is `minor`.

Without a revspec, the base comes from the CI's pull-request variables, else
the remote's default branch. The GitHub Action, GitLab template and SARIF
upload are in [Repowise in CI](../start/CI.md).

## Accuracy and limits

Each result is a regular-expression match with a little parsing. Read every
result as a place to look.

- No taint analysis or dataflow. Whether attacker input reaches a call is not
  computed: `eval_call` fires the same on a constant and on a request parameter.
- No framework semantics. Missing authorization, permissive CORS, unvalidated
  redirects and missing ownership checks are out of reach.
- The registry covers Python, JS/TS, Java and C#. `pickle_loads`, `os_system`,
  `subprocess_shell_true` and `fstring_sql` are Python idioms. On Go or Rust,
  `eval`/`exec` and the secret kinds are most of what can fire, and a quiet
  report reflects the registry's shape.
- In Java and C#, a value is followed inside one method only. SQL grown in a
  `StringBuilder`, or returned by another method, is not reported.
- Secret detection matches shapes, with no entropy scoring. Providers outside
  the eight vendor shapes are caught only through custom patterns. Use gitleaks
  or trufflehog for full secret scanning.
- No advisory feed. Package advisories come from a file you import
  (`repowise packages import`, see
  [package advisories](../reference/PACKAGE_USAGE.md#advisories-and-tiers)).
- `weak_hash` fires on an MD5 checksum unless the call passes
  `usedforsecurity=False`. `unsafe_inner_html` ships at `med` because it cannot
  tell a name pointing at a pinned constant from a dynamic value.
- The five JS/TS kinds are hand-checked on a 17-repository, 1,109-file corpus;
  per-kind results are in
  [architecture/security.md](../architecture/security.md#precision-checks).
- A CI pass means no pattern matched a changed line, nothing more.

## Where it shows up

| Surface | Where |
|---|---|
| CLI | `repowise security scan --history`, `repowise security check`, `repowise hook install --security`; package advisories: `repowise packages import`, `vulns`, `check` |
| MCP | The `security_signals` block on `get_risk`; `advisory_call` on `get_risk` and `advisories` on `package:` cards once an advisory document is imported |
| Dashboard | The Security tab of the Code Health page |
| REST | `GET /api/repos/{repo_id}/security` |
| CI | The GitHub Action's `security` gate (annotations, SARIF) and the GitLab template (Code Quality) |

## Reference

### `repowise security scan`

| Flag | Meaning |
|---|---|
| `--history` | Walk every tracked revision. Without it the command only prints a hint |
| `--since REV` | Lower bound (exclusive) |
| `--to REV` | Upper bound (inclusive) |
| `--all-patterns` | History mode: report the code kinds as well as secrets |
| `--path DIR` | Repository path |
| `--format` | `table` or `json` |

### `repowise security check [REVSPEC]`

| Flag | Default | Meaning |
|---|---|---|
| `--fail-on` | `high` | Lowest severity that fails: `high`, `med`, `low` |
| `--baseline FILE` | none | Accept findings listed in this file |
| `--write-baseline FILE` | none | Add this change's findings to the file and exit 0 |
| `--fail-on-baseline-growth` | off | Exit 1 when `--baseline` lists a finding the file at the change's base does not |
| `--staged` | off | Check staged changes; takes no revspec |
| `--path DIR` | cwd | A path inside the repository |
| `--format` | `table` | `table`, `json`, `markdown`, `github`, `sarif`, `gitlab` |

### `repowise security dismiss [ID]` and `repowise security dismissals`

| Command | What it does |
|---|---|
| `dismiss ID --reason R [--note N] [--expires DATE\|90d]` | Dismiss one finding in `.repowise/security-dismissals.yaml` |
| `dismiss --paths GLOB --kinds KIND --reason R ...` | Dismiss kinds under a path glob |
| `dismissals` / `dismissals list` | List every entry with its state: `active`, `expired`, `proposed` |
| `dismissals check` | Exit 1 on an expired entry, 2 on an invalid file |
| `dismissals prune` | Remove expired entries |
| `dismissals confirm ID` | Confirm an agent's proposal, signed with your git identity |

Full entries: [`repowise security`](../reference/CLI_REFERENCE.md#repowise-security).
MCP schema: [`get_risk`](../agent/MCP_TOOLS.md#get_risk).

## See also

- [INTELLIGENCE_LAYERS.md](INTELLIGENCE_LAYERS.md): every layer at a glance.
- [architecture/security.md](../architecture/security.md): matching rules per
  kind, baseline keys and the precision checks.
- [CHANGE_RISK.md](CHANGE_RISK.md): the other CI gate on a change.
- [CODE_HEALTH.md](CODE_HEALTH.md): the Code Health page that hosts the
  Security tab.
- [Repowise in CI](../start/CI.md).
