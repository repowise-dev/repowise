# Keeping the index fresh

repowise answers from its index, so the index should follow your code. On your
own machine there is usually nothing to do: `repowise init` installs git hooks
that update the index after each commit. Check them with:

```bash
repowise hook status
```

To catch up by hand at any time, run `repowise update`.

For uncommitted work or a shared server, pick another method. They can be
combined.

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
`git commit --amend` (`post-rewrite`). Your terminal is never blocked. A branch
switch does not start an update, so run `repowise update` when you want to
catch up.

`repowise init` installs the hooks by default (interactive runs ask first,
`--no-hook` skips them). To manage them yourself:

```bash
repowise hook install              # current repo
repowise hook install --workspace  # every workspace repo
repowise hook status               # add --workspace to check every repo
repowise hook uninstall            # add --workspace to remove from every repo
```

Each hook coexists with other tools' hooks in the same file. See
[How updates work](#how-updates-work) for what an update does.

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

Staged, unstaged and untracked files all reach the index without a commit.
The watcher ignores `.repowise/`, `.git/`, `node_modules/`, build output,
lockfiles and the files repowise writes itself.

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

Without the secret, a server with no key and no tokens file accepts only local
(loopback) callers. With either, a delivery needs a bearer: the key, or a token
without `tools`. Every other caller gets `403 Forbidden`. That keeps `repowise serve`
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
`401 Unauthorized`. Without the token, the same callers are accepted as with
GitHub, and every other caller gets `403 Forbidden`.

---

## 5. Gitea / Forgejo Webhook

One endpoint serves both forges.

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
`X-Forgejo-Signature`, as **bare lowercase hex with no `sha256=` prefix**. A
prefixed value or a mismatch gets `401 Unauthorized`. Without the secret, the
same callers are accepted as with GitHub, and every other caller gets
`403 Forbidden`.

A Gitea or Forgejo hook pointed at `/api/webhooks/github` also works, and is
recorded as a GitHub event.

All three endpoints match clone, ssh and web URLs of the same repository to
one registered repository. Other hosts are listed in
[GIT_HOSTS.md](../start/GIT_HOSTS.md).

---

## 6. Polling Fallback

While `repowise serve` runs, a background job polls every registered repository
every 15 minutes. New commits a webhook missed trigger an incremental update.
No configuration is needed.

When another process keeps the index current, such as an indexing worker in
another container, set `REPOWISE_EXTERNAL_INDEXER=1` on the server. It then
starts no index job of its own: the poll is off, a webhook push is stored
without a sync, and the sync, full-resync, generate, index and dead-code
analyze routes answer 409. Reads and triage writes keep working.

---

## 7. Server-owned clones

A webhook and the poller sync the checkout on the server's disk. When that
checkout is a clone nobody edits, tell the server it owns the clone so each
sync first moves it to the pushed commit. Do this once per repository.
`--no-editor-setup` keeps init from editing committed agent files, which would
count as local edits:

```bash
git clone https://gitlab.example.com/group/project.git /srv/repos/project
cd /srv/repos/project
repowise init --no-prose --yes --no-editor-setup
repowise config set managed_checkout true
repowise serve --host 0.0.0.0
```

Every sync of a managed checkout fetches the checked-out branch from its
upstream and fast-forwards to it. The poller syncs when the remote branch
differs from the last indexed commit. Credentials come from the clone's own
git config (remote URL, credential helper or SSH key for the server's user),
and nothing prompts.

When the clone has edited tracked files or commits the remote does not have,
or the fetch fails, the sync is refused with the reason in the job's error and
the server log (`managed_checkout_not_moved`). Nothing is reset or discarded.
A remote the poller cannot read is logged as
`managed_checkout_remote_unreadable` and skipped.

The setting lives in the clone's uncommitted `.repowise/config.yaml`. Leave it
off for any checkout someone edits.

---

## How updates work

### `repowise update`

1. Diff the new `HEAD` against the last synced commit (or `--since <ref>`).
2. Re-parse and rebuild the dependency graph, re-index git metadata for the
   changed files, and refresh dead code, health and decision markers.
3. Pick the affected wiki pages. In a wiki built from code: the changed files'
   pages, and those of the files they start or stop using, or are used by. In a
   wiki a model writes: the changed files' pages plus their direct importers,
   within a budget scaled to the size of the change (`--cascade-budget N` to
   override).
4. Regenerate those pages with the LLM, when the repo was indexed with docs.
   Affected pages beyond the budget are marked stale, and so are the pages of
   files a change starts or stops importing.
   `repowise update --full` refreshes them all, pricing the model's pages first.
   Once a week, with the health re-score of every file, an update renders the
   whole of a wiki built from code.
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
sync job. It refreshes the index and re-renders the changed files' pages from
structure, leaving pages a model wrote as they are. With a provider
configured, decision extraction can call the model during a sync. Set
`decisions.llm: false` to keep sync model-free.
`POST /api/repos/{id}/full-resync` regenerates every page.

---

## Concurrent updates

One update runs at a time. A second one records its commit and exits, and the
running update rolls forward to it. This also holds between containers or
machines that share the index volume.

`repowise update` looks for such a commit when it ends and runs again for it, once
per commit, and in a workspace for each repository that has one. The second run
follows the same docs settings as any update, so it can call the model.

You never need to clear a lock by hand. A crashed update's lock is cleared at
once on the same machine, and after two minutes without a sign of life from
another one. The output of background updates is in `.repowise/.update.log`.

The other files are `.update.lock` (held by the running update, in
`.repowise-workspace/` for a workspace update), `.update.pending` (the newest
commit left to process) and `.update.queued` (tells agent hooks an update is on
its way).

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

**A directory with no git commits**: `update` still works. It compares each
file's content with `.repowise/content_baseline.json`, and history-derived
signals stay empty. Once the folder is committed, updates diff commits. If the
baseline file is missing, run `repowise init` once to record it.

**"Already up to date"**: the index is already at the latest commit.

**Hook doesn't fire**: make sure the hook file is executable:
`chmod +x .git/hooks/post-commit`. `repowise hook status` shows whether it is
installed.

**Webhook returns 401**: a secret or token is set on the server but the
request's signature did not match. Check the value matches on both sides, and
the prefix: GitHub's `X-Hub-Signature-256` needs the `sha256=` prefix, while
Gitea's and Forgejo's `X-Gitea-Signature` must not have one.

**Webhook returns 403**: no secret or token is set, and the request came from a
non-local caller or, on a server with a key or a tokens file, without a bearer
that is accepted. Set `REPOWISE_GITHUB_WEBHOOK_SECRET`,
`REPOWISE_GITLAB_WEBHOOK_TOKEN` or `REPOWISE_GITEA_WEBHOOK_SECRET`, restart the
server, and redeliver the payload.

**A push does not reach a server's index**: if the checkout is a clone the
server owns, set `managed_checkout` ([above](#7-server-owned-clones)). If it is
set, the job's error says why the clone was not moved.

**Update is slow**: the first update after many commits does more work.
`repowise update --index-only` skips page regeneration when you only need the
index current.
