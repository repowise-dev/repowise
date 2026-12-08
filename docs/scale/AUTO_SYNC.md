# Keeping the index fresh

repowise answers from its index, so the index should follow your code. Pick the
method that fits your setup; they can be combined.

| Method | Best for | Requires server? |
|--------|----------|-----------------|
| [Git hooks](#1-git-hooks-recommended) | Solo developers, local repos | No |
| [File watcher](#2-file-watcher) | Local development, uncommitted work | No |
| [GitHub webhook](#3-github-webhook) | Teams, a shared repowise server | Yes |
| [GitLab webhook](#4-gitlab-webhook) | Teams, a shared repowise server | Yes |
| [Gitea / Forgejo webhook](#5-gitea--forgejo-webhook) | Self-hosted teams | Yes |
| [Polling fallback](#6-polling-fallback) | Safety net for missed webhooks | Yes |
| [Server-owned clones](#7-server-owned-clones) | A server whose checkout is a clone of GitLab, GitHub or Gitea | Yes |

Whichever you use, agents are told when the index is behind: the SessionStart
hook reports indexed commit vs `HEAD` ([HOOKS.md](../agent/HOOKS.md)), and MCP
responses carry a `stale_warning` when a file they served has changed.

---

## 1. Git Hooks (Recommended)

Runs `repowise update` in the background whenever `HEAD` moves to new code: a
commit (`post-commit`), a `git pull` or merge (`post-merge`), and a rebase or
`git commit --amend` (`post-rewrite`). Your terminal is never blocked, and a
commit that fires two of them runs one update. A branch switch does not start
one: `repowise update` catches up when you want it to. These hooks are what
update the index; the agent hooks check freshness and flag stale results, and
do not update it.

`repowise init` installs the hooks by default (interactive runs ask first;
`--no-hook` skips them). An index set up before the `post-merge` and
`post-rewrite` hooks existed gains them on its next `repowise update`. To
manage them yourself:

```bash
repowise hook install              # current repo
repowise hook install --workspace  # every workspace repo
repowise hook status               # add --workspace to check every repo
repowise hook uninstall            # add --workspace to remove from every repo
```

Each hook is marker-delimited, so it coexists with other tools' hooks in the
same file.

After each commit, pull or rebase, `repowise update` diffs the new `HEAD` against the last
synced one, refreshes the graph, git signals, dead code, health and decisions,
and regenerates the wiki pages the change affects (when the repo was indexed
with docs). See [How updates work](#how-updates-work).

---

## 2. File Watcher

Watches the working directory and updates on save. Use it when you want the
index current without committing.

```bash
repowise watch                  # current directory
repowise watch /path/to/repo
repowise watch --debounce 5000  # wait 5s after the last change (default: 2s)
repowise watch --index-only     # no model calls per save
repowise watch --workspace      # every workspace repo
```

Press `Ctrl+C` to stop.

The watcher indexes the working tree, so staged, unstaged and untracked files
all reach the index without a commit. It ignores `.repowise/`, `.git/`,
`node_modules/`, build output and other blocklisted directories, lockfiles and
non-source files, and the files repowise manages itself (`CLAUDE.md`,
`AGENTS.md`, `.mcp.json`, `.claude/`), so an update never triggers itself.

On a repo indexed with docs, each trigger regenerates the changed files' pages
with a model. `--index-only` keeps the index current at no model cost and
leaves the prose for a later `repowise update`.

---

## 3. GitHub Webhook

For a shared repowise server. GitHub sends a push event to the server, which
runs an incremental update.

You need a server reachable from GitHub, and a webhook secret for any server
exposed beyond localhost.

```bash
repowise serve                             # http://localhost:7337
repowise serve --host 0.0.0.0 --port 8080  # custom bind
export REPOWISE_GITHUB_WEBHOOK_SECRET="your-secret-here"
```

In your GitHub repo, open **Settings > Webhooks > Add webhook**:

1. **Payload URL:** `https://your-server.example.com/api/webhooks/github`
2. **Content type:** `application/json`
3. **Secret:** the value of `REPOWISE_GITHUB_WEBHOOK_SECRET`
4. **Events:** **Just the push event**

Push a commit and check **Recent Deliveries**. A working setup returns `200`
with `{"event_id": "...", "status": "accepted"}`.

### Security (GitHub)

With `REPOWISE_GITHUB_WEBHOOK_SECRET` set, every request must carry a valid
HMAC-SHA256 signature in `X-Hub-Signature-256`. A missing `sha256=` prefix or a
mismatched signature gets `401 Unauthorized`.

Without the secret, the server accepts only local (loopback) callers and
rejects everything else with `403 Forbidden`. That keeps `repowise serve`
usable for local testing, but it is not safe for a server reachable from the
internet. Set the secret before exposing the server.

---

## 4. GitLab Webhook

Same idea as GitHub, with a different endpoint and token check.

```bash
export REPOWISE_GITLAB_WEBHOOK_TOKEN="your-token-here"
```

In your GitLab project, open **Settings > Webhooks**:

1. **URL:** `https://your-server.example.com/api/webhooks/gitlab`
2. **Secret token:** the value of `REPOWISE_GITLAB_WEBHOOK_TOKEN`
3. **Trigger:** **Push events**

### Security (GitLab)

With `REPOWISE_GITLAB_WEBHOOK_TOKEN` set, the server compares it with the
`X-Gitlab-Token` header in constant time and rejects a mismatch with
`401 Unauthorized`. Without the token, only local callers are accepted and every
other caller gets `403 Forbidden`, as with GitHub.

---

## 5. Gitea / Forgejo Webhook

One endpoint serves both: Forgejo is a Gitea fork and still sends the
`X-Gitea-*` headers alongside its own `X-Forgejo-*` ones.

```bash
export REPOWISE_GITEA_WEBHOOK_SECRET="your-secret-here"
```

In your repository, open **Settings > Webhooks > Add Webhook > Gitea**
(**Forgejo** on Forgejo):

1. **Target URL:** `https://your-server.example.com/api/webhooks/gitea`
2. **HTTP Method:** `POST`
3. **POST Content Type:** `application/json`
4. **Secret:** the value of `REPOWISE_GITEA_WEBHOOK_SECRET`
5. **Trigger On:** **Push Events**

### Security (Gitea / Forgejo)

With `REPOWISE_GITEA_WEBHOOK_SECRET` set, every request must carry a valid
HMAC-SHA256 digest of the raw body in `X-Gitea-Signature` or
`X-Forgejo-Signature`. Both forges send it as **bare lowercase hex with no
`sha256=` prefix**, which is the one way their delivery differs from GitHub's;
a prefixed value is rejected with `401 Unauthorized`, as is a mismatch.

Without the secret, only local callers are accepted and every other caller gets
`403 Forbidden`, as with GitHub and GitLab.

Gitea and Forgejo also send GitHub's `X-Hub-Signature-256` for compatibility,
so an existing hook pointed at `/api/webhooks/github` keeps working; it is
recorded as a GitHub event. Use this endpoint to have the delivery
attributed to the forge that sent it, and to give it its own secret.

All three endpoints match the payload's repository to a registered one by a
canonical key, so clone, ssh and web URLs of the same repository match, case
aside. Other hosts are listed in [GIT_HOSTS.md](../start/GIT_HOSTS.md).

---

## 6. Polling Fallback

While `repowise serve` runs, a background job polls every registered repository
every 15 minutes. New commits a webhook missed trigger an incremental update.
No configuration is needed.

---

## 7. Server-owned clones

A webhook and the poller start a sync of the checkout on the server's disk. On
a developer's machine that checkout is the working tree, so the sync indexes
what is there. On a server whose checkout is a clone, nothing moves the clone
when someone pushes, so the index would stay where the clone was made.

Tell the server it owns the clone, once per repository. `--no-editor-setup`
keeps init from editing agent files such as a committed `CLAUDE.md`, which
would count as local edits:

```bash
git clone https://gitlab.example.com/group/project.git /srv/repos/project
cd /srv/repos/project
repowise init --no-prose --yes --no-editor-setup
repowise config set managed_checkout true
repowise serve --host 0.0.0.0
```

For a managed checkout, every server sync first fetches the branch the clone
has checked out from its upstream and fast-forwards to it:

- The GitLab, GitHub or Gitea push webhook syncs the pushed commit.
- The poller compares the remote branch (read with `git ls-remote`, no fetch)
  with the last indexed commit, and syncs when they differ.
- The fetch runs inside `.repowise/.update.lock`, so it never overlaps a
  `repowise update` or another sync.
- Credentials come from the clone's own git config: the remote URL, a
  credential helper or an SSH key for the user the server runs as. Nothing
  prompts; a missing credential fails the fetch.

A managed checkout holds no local work. When it has edited tracked files, or
commits the remote does not have, the sync is refused with that reason in the
job's error and the server log (`managed_checkout_not_moved`); nothing is reset
or discarded. A fetch that fails (network, credentials, a deleted branch) is
refused the same way, and the checkout and the index stay where they were. SSH
runs in batch mode unless the clone sets `core.sshCommand`, so an unknown host
key fails the fetch instead of waiting. A remote the poller cannot read is
logged as `managed_checkout_remote_unreadable` and skipped.

Until the cause is fixed, each poll after a push starts a sync that is refused
again, so the job list shows the reason every 15 minutes.

The setting lives in the clone's `.repowise/config.yaml`, which is not
committed, so a teammate's working tree never inherits it. Leave it off for any
checkout someone edits.

---

## How updates work

### `repowise update`

1. Diff the new `HEAD` against the last synced commit (or `--since <ref>`).
2. Re-parse and rebuild the dependency graph, re-index git metadata for the
   changed files, and refresh dead code, health and decision markers.
3. Pick the affected wiki pages: the changed files' pages plus their direct
   importers, within a budget scaled to the size of the change
   (`--cascade-budget N` to override).
4. Regenerate those pages with the LLM, when the repo was indexed with docs.
   Affected pages beyond the budget are marked stale, not regenerated;
   `repowise update --full` refreshes them all, pricing the model's pages first.
5. In a workspace, re-run the cross-repo analysis.
6. Save the new `HEAD` as the last synced commit.

```bash
repowise update                        # diff since last sync
repowise update --since abc123         # diff from a specific commit
repowise update --dry-run              # show affected pages, regenerate nothing
repowise update --cascade-budget 50    # allow more pages (default: auto)
repowise update --index-only           # refresh the index, no model calls
```

### Workspaces

`repowise update --workspace` updates every stale repo, then re-runs the
cross-repo analysis (co-changes, package dependencies, API contracts). Each repo
uses its own docs setting; `--docs` / `--no-docs` override it for the run.
`--repo <alias>` targets one repo. See [WORKSPACES.md](WORKSPACES.md).

### Server sync

`POST /api/repos/{id}/sync`, a webhook push and the poller all run the same
sync job. It re-parses the repo, re-indexes git metadata, and rescans dead code
and decisions, then re-renders the pages of the changed files from structure,
with no model call; pages a model wrote stay as they are. With a provider
configured, decision extraction can call the model during a sync; set
`decisions.llm: false` to keep sync model-free. With no provider configured a
sync makes no model calls. `POST /api/repos/{id}/full-resync` regenerates every
page.

---

## Concurrent updates

Rapid commits through the post-commit hook and a manual `repowise update` can
start updates at once. One update runs at a time; a second one that finds the lock held
records its commit and exits, and the running update rolls forward to it.

| File | Purpose |
|------|---------|
| `.repowise/.update.lock` | Held by the running update. Records its PID, a process creation token and the target commit, so a lock left by a crashed update is cleared. A workspace update uses `.repowise-workspace/.update.lock` |
| `.repowise/.update.queued` | Written by the post-commit hook before it starts the background update, so agent hooks stop reporting a stale wiki right away |
| `.repowise/.update.pending` | Written by an update that found the lock held. Carries the newest HEAD, which the running update processes in an extra pass before it exits |
| `.repowise/.update.log` | Output of background updates. Capped at 256 KB, keeping the last 64 KB |

---

## Environment variables

| Variable | Used by | Description |
|----------|---------|-------------|
| `REPOWISE_GITHUB_WEBHOOK_SECRET` | Server | HMAC secret for GitHub webhook verification |
| `REPOWISE_GITLAB_WEBHOOK_TOKEN` | Server | Token for GitLab webhook verification |
| `REPOWISE_GITEA_WEBHOOK_SECRET` | Server | HMAC secret for Gitea / Forgejo webhook verification |

Provider API keys, the database URL and the API token are listed in
[CONFIG.md](../reference/CONFIG.md#environment-variables). Keys saved to
`.repowise/.env` during `repowise init` are loaded by `update` automatically.

---

## Troubleshooting

**"No previous sync found"**: run `repowise init` first.

**A directory with no git commits**: `update` still works. With no commit to
diff from, it compares each file's content with what the last run recorded in
`.repowise/content_baseline.json`. The history-derived signals stay empty, as
they are after `init`. Once the folder is committed to git, the next `update`
records that commit and diffs commits from then on. An index built this way
by an older version has no baseline yet; run `repowise init` once to record it.

**"Already up to date"**: the index is already at the latest commit.

**Hook doesn't fire**: make sure the hook file is executable:
`chmod +x .git/hooks/post-commit`. `repowise hook status` shows whether it is
installed.

**Webhook returns 401**: a secret or token is set on the server but the
request's signature did not match. Check the value matches on both sides, and
the prefix: GitHub's `X-Hub-Signature-256` needs the `sha256=` prefix, while
Gitea's and Forgejo's `X-Gitea-Signature` must not have one.

**Webhook returns 403**: no secret or token is set, and the request came from a
non-local caller. Set `REPOWISE_GITHUB_WEBHOOK_SECRET`,
`REPOWISE_GITLAB_WEBHOOK_TOKEN` or `REPOWISE_GITEA_WEBHOOK_SECRET`, restart the
server, and redeliver the payload.

**A push does not reach a server's index**: if the checkout is a clone the
server owns, set `managed_checkout` ([above](#7-server-owned-clones)). If it is
set, the job's error says why the clone was not moved.

**Update is slow**: the first update after many commits does more work.
`repowise update --index-only` skips page regeneration when you only need the
index current.
