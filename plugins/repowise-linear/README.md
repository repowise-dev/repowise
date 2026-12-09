# repowise-linear

Linear issues for [repowise](https://github.com/repowise-dev/repowise). A
commit tied to a Linear bug counts as a fix in prior defects, change risk and
health, even when its message never says "fix". Decisions and changes show
the issue (`ENG-42 (bug, Done): Checkout fails on an empty cart`).

It is an `issue-source` plugin registered as `linear`.

## Install

```bash
repowise plugins add linear
```

`repowise plugins add` (repowise 0.64 or later) installs it where repowise
runs, whether that is a `uv tool`, `pipx`, virtualenv or conda install, and
lists the settings left. By hand, install it into the same environment as
repowise (`pipx inject repowise repowise-linear`, or `pip install
repowise-linear` with repowise's own pip), then check it with
`repowise plugins`.

## Configure

Create a personal API key in Linear's settings (the API section). Read
access is enough. Then, in a repository repowise has indexed:

```bash
repowise config set-secret REPOWISE_PLUGIN_LINEAR_TOKEN   # paste the key when asked
repowise sources sync --source linear
```

`repowise update` syncs it too from then on. An OAuth access token works in
the same variable: a key starting `lin_api_` is sent as Linear expects a
personal key, anything else as a Bearer token.

| Setting | Default | What it does |
|---------|---------|--------------|
| `REPOWISE_PLUGIN_LINEAR_TOKEN` | (required) | Personal API key or OAuth access token. A secret, saved with `repowise config set-secret` in the git-ignored `.repowise/.env`, or exported |
| `plugins.linear.teams` | every team the token can see | Team keys whose issues commits may name |
| `plugins.linear.bug_labels` | `bug`, `defect`, `regression`, `incident` | Labels that make an issue a bug, matched without case |

```bash
repowise config set plugins.linear.teams '["ENG", "OPS"]'
repowise config set plugins.linear.bug_labels '["bug", "crash"]'
```

## What it links

A commit is linked to an issue when:

- **its message names the issue**, as `ENG-42: handle empty carts` or
  `Handle empty carts (ENG-42)`. Only your teams' keys count, so `UTF-8` or
  `RFC-7231` never read as issues. Every commit that names the issue is
  linked, so follow-up work on a bug counts too. An issue moved to another
  team is still found under its old identifier.
- **its merged pull or merge request closes the issue** in Linear's GitHub or
  GitLab integration (a closing magic word, the branch name or the title names
  the issue). This links squash-merged work whose commit message carries only
  the pull request number, such as `Handle empty carts (#12)`. A pull request
  that is only "part of" or "related to" an issue links nothing, and neither
  does a link pasted onto the issue by hand.

A commit or pull request that names 5 issues or more, such as release notes
or a branch merge, is a rollup and gives no links. A revert gives none
either. When two pull requests close the same issue, the oldest one keeps the
link.

## How bugs are decided

Linear has no issue types, so labels decide:

| Labels | Type | Counts as a fix |
|--------|------|-----------------|
| a label named `incident` from `bug_labels` | `incident` | yes |
| any other label from `bug_labels` | `bug` | yes |
| `Feature` or `Improvement` | `feature` | no |
| anything else | `other` | no |

The link keeps the issue's workflow state (`Done`, `In Progress`), title and
URL. The plugin reads issues, labels, workflow states, team keys and pull
request attachments. It never reads assignees, creators, comments or email
addresses.

## Rate limits and remotes

- A rate limit or an outage stops the sync with a message saying when to try
  again. The links read so far are kept, and the next `repowise update` picks
  up the rest.
- The pull request path needs a GitHub or GitLab `origin` remote, and Linear
  matches pull request URLs exactly, so the remote must spell the owner and
  repository as the forge does.

## Develop

```bash
pip install -e "plugins/repowise-linear[test]"
pytest plugins/repowise-linear/tests
```

How to write, test and publish a plugin is in the
[plugin guide](https://github.com/repowise-dev/repowise/blob/main/docs/reference/PLUGINS.md).
