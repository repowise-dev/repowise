# repowise-sentry

Reads your production errors from Sentry on a schedule and stores them in
[repowise](https://github.com/repowise-dev/repowise) as production
`error_event` runs. Each error group is placed on the function that raises
it, next to the route it breaks, the tests that cover it and the changes to
read, so your agent gets one answer it can act on instead of an event to
browse.

It is the `evidence-source` named `sentry`. It only reads: the unresolved
issues seen since the last sync and each one's latest event. It never
changes anything in Sentry.

The same settings also make it an `issue-source`: a commit Sentry records as
resolving an error counts as a fix in repowise's bug history
([Fixes from Sentry](#fixes-from-sentry)).

## Get started

```bash
repowise plugins add sentry   # installs it where repowise runs
repowise config set plugins.sentry.org acme
repowise config set plugins.sentry.projects api
repowise config set-secret REPOWISE_PLUGIN_SENTRY_TOKEN   # asks for the token, saves it git-ignored
repowise sources sync --source sentry
```

The sync prints the first answer, not a count:

```
stored 41 error groups (production, 11-29..12-06): 33 placed on a function, 8 not (library 5, release unknown 3)
top: KeyError in app/api/users.py::get_user  812 events, 97 users  GET /api/users/{id}  sample at 1a2b3c4d
ask your agent: "why does GET /api/users/{id} fail in production?"
```

No token handy? Open any event in Sentry, save its JSON, and run
`repowise evidence add event.json`. That works offline.

## The token

Create an **internal integration** in Sentry (Settings > Developer Settings >
Custom Integrations > Create New Integration > Internal Integration) with
read access to **Organization**, **Project** and **Issue & Event**
(`org:read`, `project:read`, `event:read`), and copy its token. A personal
user token with the same scopes works too.

An organization auth token (`sntrys_...`) is refused: it only carries
`org:ci`, which uploads source maps and cannot read issues. A token Sentry
rejects is reported with the scope it needs. The token is never shown.

## Set the release to the commit SHA

repowise places a stack only at the commit it ran. It reads that commit from
the event's release, and only when the release is the full 40-character
commit SHA. Any other release leaves the group listed as "release unknown",
with no function. Most SDKs read `SENTRY_RELEASE` from the environment, so
setting it where you deploy is enough:

```bash
export SENTRY_RELEASE=$(git rev-parse HEAD)
```

Or set it in code:

| SDK | One line |
|---|---|
| Python | `sentry_sdk.init(dsn=DSN, release=os.environ["GIT_SHA"])` |
| JavaScript / Node | `Sentry.init({ dsn: DSN, release: process.env.GIT_SHA })` |
| Go | `sentry.Init(sentry.ClientOptions{Dsn: dsn, Release: os.Getenv("GIT_SHA")})` |
| Java / Kotlin | `Sentry.init(o -> { o.setDsn(dsn); o.setRelease(System.getenv("GIT_SHA")); });` |
| .NET | `SentrySdk.Init(o => { o.Dsn = dsn; o.Release = Environment.GetEnvironmentVariable("GIT_SHA"); });` |
| Ruby | `Sentry.init { \|c\| c.dsn = DSN; c.release = ENV["GIT_SHA"] }` |
| PHP | `\Sentry\init(['dsn' => $dsn, 'release' => getenv('GIT_SHA')]);` |
| C / C++ (sentry-native) | `sentry_options_set_release(options, GIT_SHA);` (or `SENTRY_RELEASE` in the environment) |

`GIT_SHA` here is the full commit SHA your build or deploy sets.

For C and C++, Sentry needs the build's debug files to name functions and
lines: upload them with `sentry-cli debug-files upload` for each build. Then
set `plugins.sentry.runtime_root` to the source root the build compiled from,
as its debug information records it (`/build/src`), so frames are read
against your checkout.

## Settings

| Setting | Default | What it does |
|---|---|---|
| `REPOWISE_PLUGIN_SENTRY_TOKEN` | required | The token above. A secret, saved with `repowise config set-secret` or exported |
| `plugins.sentry.org` | required | Organization slug |
| `plugins.sentry.projects` | required | Project slugs whose errors this repository raises |
| `plugins.sentry.environments` | `[production]` | Environments to read |
| `REPOWISE_PLUGIN_SENTRY_BASE_URL` | `https://sentry.io` | Where the token is sent: `https://de.sentry.io` for an EU organization, or your self-hosted URL, with no user or password in it. Environment only |
| `plugins.sentry.runtime_root` | the checkout | The directory the code ran from in production (`/app`), when stack paths are absolute |
| `plugins.sentry.max_groups` | `500` | Most issues a sync reads per project and environment, most frequent first |

Set the plain ones with `repowise config set plugins.sentry.<name> <value>`.
The token is read from the environment (or the repository's
`.repowise/.env`) and never written to a file or a message. The instance URL
is read from the environment only, never from the repository's
`.repowise/config.yaml` or `.repowise/.env`: a cloned repository cannot send
your token somewhere else. A Sentry project that two
repositories share is configured in each of them.

## What each sync stores

- **The first sync** reads the last 7 days.
- **Each later sync** reads from where the last one ended to the last whole
  hour, so a sync retried within the hour reads the same window.
- **A sync less than an hour after the last** stores nothing and says when
  the next window is due. It is not a failure.
- **Each project and environment** becomes one run for the window, also
  when it had no errors, so "no errors over 12-05..12-06" is a stored fact.
- **Per issue:** its event count and affected users in the window, and its
  latest event in that environment and window as the sample whose stack is placed.

Sentry's rate limits are respected: a budget that resets within a few
seconds is waited out. A longer one, a `429` or a sync that
runs out of time stops with the cursor where it was, so the next sync reads
the whole window again and stores the same runs.

The plugin hands repowise the same `sentry-issues` export that
`repowise evidence add` reads. Before it does, each sample loses its
breadcrumbs, the user block and user tags, everything in the request but the method, and every frame's
local variables and surrounding source lines, which no reader uses and which
hold personal data. An export stays under 80% of repowise's input cap; past
that, the least frequent issues are counted as left out. repowise's reader
then keeps only the exception type, whether it was handled, the level, the
frames, the release and the route. Messages, request data, user ids and
breadcrumbs are never stored.

## Fixes from Sentry

When a commit message says `Fixes API-4F2` and a release ships that commit,
Sentry resolves the issue and records the commit that resolved it. With this
plugin configured, repowise counts that commit as a bug fix: in each file's
prior defects, change risk, health, `get_context`'s fix history and change
cards. Nothing else to set up: the same org, projects and token.

A commit counts only when Sentry itself records that it resolved the issue:
the issue's activity names the commit (resolved in a release that shipped it,
or resolved in that commit), or the issue is resolved and its resolution is
the commit. These never count:

- a commit message naming an issue Sentry did not resolve;
- an issue resolved with no commit, in the next release, or in a release
  picked by hand (a release's commit list is everything it shipped, not what
  fixed the issue);
- an issue resolved in a pull request, since Sentry names no commit;
- anything but an error: only unhandled errors, or errors at level `error` or
  `fatal`, count. A handled warning, info messages, performance and cron
  issues do not;
- a revert, and a commit naming five issues or more (a release-notes rollup);
- a commit that is not in this repository's history, such as one from another
  repository that reports to the same project. It is skipped and counted.

Each sync reads the commits repowise's bug history covers, finds the short ids
of the configured projects after fix words (`Fixes`, `Closes`, `Resolves`, as
Sentry reads them), and asks Sentry about each issue: two requests per issue,
none when no message names one, at most the newest 200 issues per sync. An
issue resolved in a commit whose message never names it is not found.

A sync only adds fixes. Sentry deletes an issue once its events age past
retention, but the commit that resolved it stays a fix, so a fix repowise
stored is kept.

```
$ repowise sources sync --source sentry
issue-source sentry: stored 2 issue links (2 to a bug or incident). 2 commits count as fixes: Sentry resolved API-4F2, API-4F3. Next: repowise update
```

The fix is quoted as `sentry:API-4F2 (bug): KeyError in app.db in load`, with
a link to the issue on your Sentry instance where a page lists links. The
`sentry:` prefix keeps a Sentry issue apart from a Jira issue with the same
key. The quote holds the exception type and where it was raised, never the
error's message.

## Develop

```bash
pip install -e ".[test]"
repowise plugins check
pytest
```

The tests answer every request from a fake Sentry in `tests/conftest.py`; none
touches the network.
