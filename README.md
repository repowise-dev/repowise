<!-- mcp-name: dev.repowise/repowise -->

<div align="center">

<p><a href="https://www.repowise.dev/?src=oss_readme_hero"><picture>
  <source media="(max-width: 640px)" srcset="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/hero-phone.webp" />
  <img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/hero-wide.webp" alt="Repowise. Keep up with the code your agents write. A code graph knows what calls what. Repowise also knows what broke last time. 53% fewer input tokens, 33% lower agent cost, 99% of call links correct, checked against compilers. Example: you ask an agent to add a 20% discount at checkout. A code graph shows the website, the mobile app, the emails and the tests that use checkoutTotal. Repowise adds that a discount once came off twice, that it is edited with the receipt code in 9 of 10 commits, that the team agreed discounts come off before tax, and that expired coupons crash it in production. In the edit, your agent applies the discount before tax and updates the receipt. Before the merge, the PR bot flags a discount taken after tax." width="100%" />
</picture></a></p>

<p><strong>Repowise is an open source index that joins your code to its past bugs, related changes, team decisions and production errors.</strong><br />
Your agent asks it before it edits. The PR bot checks every pull request against it before you merge.</p>

<p>
  <a href="https://repowise.dev/repo/repowise-dev/repowise"><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/button-live-dark.png" /><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/button-live-light.png" height="44" alt="Explore a live repo" /></picture></a>
  <a href="https://www.repowise.dev/login?mode=signup&src=oss_readme_hero"><picture><source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/button-hosted-dark.png" /><img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/button-hosted-light.png" height="44" alt="Start free on hosted" /></picture></a>
</p>

<p>
  <a href="https://www.repowise.dev/bot?src=oss_readme_bot">Install the PR bot</a> ·
  <a href="https://github.com/repowise-dev/repowise/blob/main/docs/BENCHMARKS.md">Benchmarks</a> ·
  <a href="https://docs.repowise.dev">Docs</a> ·
  <a href="https://discord.gg/cQVpuDB6rh">Discord</a> ·
  <a href="https://github.com/repowise-dev/repowise/blob/main/README.zh-CN.md">简体中文</a>
</p>

<p><sub>Runs on your machine · No API key to index · 31 languages · Claude Code, Codex, Cursor and any MCP client</sub></p>

</div>

<a id="quickstart"></a>
<a id="quick-start"></a>
<a id="set-it-up-in-one-line"></a>

## Set it up in one line

Open your coding agent in your repository and paste:

```text
Read https://docs.repowise.dev/setup.md and set up Repowise in this repository.
```

It installs Repowise, indexes the repo, connects itself, and asks you before anything
costs money. To do it by hand (Python 3.11+ and Git):

```bash
uv tool install repowise          # or: pipx install repowise
cd /path/to/your/repo
repowise init --yes --no-prose    # builds the index and connects Claude Code. No key, no spend.
repowise serve                    # opens the local dashboard (needs Node 20+)
```

Then ask your agent: *"Which file here has had the most bug fixes? What broke, and what depends on it?"*

[Quickstart for every agent](https://github.com/repowise-dev/repowise/blob/main/docs/start/QUICKSTART.md) ·
[Troubleshooting](https://github.com/repowise-dev/repowise/blob/main/docs/start/TROUBLESHOOTING.md)

<a id="your-agent-stops-guessing"></a>
<a id="what-it-does"></a>

## What your agent can ask

Follow a function from its callers to the bugs it had, the files that change with it, the
decisions behind it and the errors it raises in production.

| Your agent asks | Repowise answers from |
|---|---|
| What calls this, here and in our other repos? | The [call graph](https://github.com/repowise-dev/repowise/blob/main/docs/layers/GRAPH.md), and the [APIs matched between repos](https://github.com/repowise-dev/repowise/blob/main/docs/scale/WORKSPACES.md) |
| What broke here before? | [Bug fixes in git](https://github.com/repowise-dev/repowise/blob/main/docs/layers/BUG_HISTORY.md), traced to the file and function |
| What usually changes with this file? | [Files that keep landing in the same commits](https://github.com/repowise-dev/repowise/blob/main/docs/layers/CHANGE_RISK.md) |
| Why is it built this way? | [Decisions](https://github.com/repowise-dev/repowise/blob/main/docs/layers/DECISIONS.md) from ADRs, comments, pull requests and agent sessions |
| Which tests should I run? | Your [coverage report](https://github.com/repowise-dev/repowise/blob/main/docs/layers/TEST_INTELLIGENCE.md), or the call graph when you have none |
| Is this safe to merge? | The [change's risk](https://github.com/repowise-dev/repowise/blob/main/docs/layers/CHANGE_RISK.md), scored against your repo's own recent commits |
| Why is it slow, or failing? | [Profiles and production errors](https://github.com/repowise-dev/repowise/blob/main/docs/layers/RUNTIME_EVIDENCE.md), placed on the function |

Your agent asks through [**ten MCP tools**](https://github.com/repowise-dev/repowise/blob/main/docs/agent/MCP_TOOLS.md), and Repowise builds the
index without calling a model.

<a id="know-whats-dangerous-before-you-merge"></a>
<a id="the-pr-bot"></a>

## Checked again before you merge

The [PR bot](https://www.repowise.dev/bot?src=oss_readme_bot) reviews each pull request against the same index your agent
uses, and says what to fix first in one comment.

<a href="https://www.repowise.dev/bot?src=oss_readme_bot"><picture>
  <source media="(max-width: 640px)" srcset="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/pr-review-phone.webp" />
  <img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/pr-review.webp" alt="What the PR bot checks, on an example pull request that adds a 20% discount. Bugs: the discount comes off after tax. Callers: the mobile app still calls the old version. Related files: the order email usually changes too, in 8 of 10 commits. Tests: no test reaches expired coupons. Code health: the checkout file got harder to change. Security: no secrets or risky calls added. Fix first: take the discount off before tax. Ask to review: Maya, checkout owner." width="100%" />
</picture></a>

[See a real review](https://github.com/repowise-dev/repowise/pull/7356) on our own repo. The checks are free on public repos. AI review costs about 20 cents a pull request, and the
first 3 are free, up to 50 cents. Risk, tests, coverage and secrets also run on your machine
and in [any CI](https://github.com/repowise-dev/repowise/blob/main/docs/start/CI.md):

```bash
repowise risk main..HEAD              # how risky, what it reaches, what the diff forgot
repowise impacted-tests main..HEAD    # only the tests this change needs
```

Put your own default branch in place of `main`.

<a id="why-repowise"></a>
<a id="pick-what-you-came-for"></a>

## What you get

<table>
<tr>
<td width="50%" valign="top">
<img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/feature-map.webp" alt="Architecture map of a repository: files grouped into parts, with a band for each strong link between them" width="100%" />
<h3>Understand the whole codebase</h3>
A <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/WIKI.md">wiki</a> with a page for every module and key file, an <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/GRAPH.md">architecture map</a>, <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/OWNERSHIP.md">owners</a>, and docs <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/DOC_DRIFT.md">checked against the code</a>.
</td>
<td width="50%" valign="top">
<a id="code-health"></a>
<img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/feature-health.webp" alt="Code health map: every file as a circle inside its folder, coloured from healthy green to red" width="100%" />
<h3>Fix what matters first</h3>
A 1 to 10 <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/CODE_HEALTH.md">health score</a> for every file, ranked fixes, <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/REFACTORING.md">refactoring plans</a> your agent can follow, <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/DEAD_CODE.md">dead code</a> and <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/SECURITY.md">leaked secrets</a>.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a id="past-one-repo"></a>
<img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/feature-system-map.webp" alt="System map of a shop: the front end selected, with lines to the four services it calls" width="100%" />
<h3>Work across repositories</h3>
<a href="https://github.com/repowise-dev/repowise/blob/main/docs/scale/WORKSPACES.md">Workspaces</a> index your repos together. Change the checkout API and see which services call it, over HTTP, gRPC or events, and which tests to run in the other repos.
</td>
<td width="50%" valign="top">
<a id="how-your-code-runs"></a>
<img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/readme/feature-production.webp" alt="Three production errors, each with its route and the function and line that raised it" width="100%" />
<h3>See what is slow or failing</h3>
Errors from Sentry or OpenTelemetry on the function that raised them, and <a href="https://github.com/repowise-dev/repowise/blob/main/docs/layers/RUNTIME_EVIDENCE.md">profiles</a> that say whether your fix made it faster.
</td>
</tr>
</table>

<a id="measured-against-the-field"></a>

## Measured

| 53% fewer input tokens | 33% lower agent cost | 99% of call links correct, checked against compilers |
|:---:|:---:|:---:|

Token and cost figures are from 9 heavy tasks, with written docs and semantic search on. The free
index alone gave 50% fewer input tokens and the same 33% lower cost. [How we measured](https://github.com/repowise-dev/repowise/blob/main/docs/BENCHMARKS.md)

Side by side with other context tools, across 43 questions about Django, Codex wrote the
fewest tokens with Repowise:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/bench/agent-output-tokens-dark.svg" />
  <img src="https://raw.githubusercontent.com/repowise-dev/repowise/main/.github/assets/bench/agent-output-tokens.svg" alt="Output tokens an agent writes to reach an answer across 43 django questions on Codex: repowise 1,250, CodeGraph 1,383, Serena 1,550, Graphify 1,658, code-review-graph 1,710, bare agent 1,828" width="100%" />
</picture>

On Go and TypeScript, **no tool that finds as much of the call graph gets more of it right**.
The health score finds **2.3x as many files that later needed a bug fix** as CodeScene, in
the same review budget. [Every benchmark](https://github.com/repowise-dev/repowise/blob/main/docs/BENCHMARKS.md)

<a id="hosted"></a>
<a id="for-teams-and-enterprises"></a>

## Run it yourself, or let us run it

| | On your machine | [Hosted](https://www.repowise.dev/?src=oss_readme_section) |
|---|---|---|
| **Best for** | You and your agent | A team, or anyone who wants nothing to run |
| **Index** | Built locally, updated as you commit | Built in the cloud, updated on every push with Pro and Teams |
| **Agents** | Claude Code, Codex, Cursor and more | Those, plus Claude.ai and ChatGPT |
| **Pull requests** | Checks in your CI | The PR bot, with AI review |
| **Also** | Local workspaces, your own model or none, works offline | Shared workspaces, Jira and Confluence, one bill for the team |
| **Price** | Free | [Free for public repos](https://www.repowise.dev/pricing) |
| | [Set it up](#quickstart) | [Start free](https://www.repowise.dev/login?mode=signup&src=oss_readme_section) |

Already indexed? `repowise publish` puts a public repo on repowise.dev in one command.
For your own cloud, air-gapped networks, SSO or audit evidence, see
[Enterprise](https://github.com/repowise-dev/repowise/blob/main/docs/business/COMMERCIAL.md).

<a id="supported-languages"></a>
<a id="supported-agents-and-editors"></a>

## Works with what you use

- **Agents:** nine agents wired end to end, including Claude Code, Codex, Cursor, VS Code and
  Copilot CLI. Any other MCP client takes one snippet. [Agents](https://github.com/repowise-dev/repowise/blob/main/docs/agent/INTEGRATIONS.md)
- **Languages:** 45 in all. 31 parsed in full, from Python, TypeScript, Java, Go, Rust, C# and C++ to
  COBOL. 6 more get an import graph and 8 get git history. [Languages](https://github.com/repowise-dev/repowise/blob/main/docs/layers/LANGUAGE_SUPPORT.md)
- **Frameworks:** routes from 30+ web frameworks, including Express, Next.js, FastAPI, Django, Spring,
  ASP.NET, Rails and Laravel, matched across repos with their callers. Also gRPC, Kafka, RabbitMQ and
  shared database tables. [Full list](https://github.com/repowise-dev/repowise/blob/main/docs/scale/WORKSPACES.md#api-contract-extraction)
- **Editor:** risk, health and callers inside [VS Code](https://github.com/repowise-dev/repowise/blob/main/docs/agent/VSCODE.md).
- **Git and CI:** GitHub, GitLab, Bitbucket and any host you can clone from.
  [Git hosts](https://github.com/repowise-dev/repowise/blob/main/docs/start/GIT_HOSTS.md)
- **Your other tools:** Sentry, OpenTelemetry, Postgres and Linear, or
  [write a plugin](https://github.com/repowise-dev/repowise/blob/main/docs/reference/PLUGINS.md).

## Privacy and license

The index lives on your machine and holds no copy of your source. Written docs and answers are
optional, and use your own model provider or a local one. The CLI sends anonymous usage counts,
never code, paths or repo names, and `repowise telemetry disable` turns them off.
[What is collected](https://github.com/repowise-dev/repowise/blob/main/docs/reference/TELEMETRY.md) ·
[Security review](https://github.com/repowise-dev/repowise/blob/main/docs/business/SECURITY_COMPLIANCE.md)

Repowise is [AGPL-3.0](https://github.com/repowise-dev/repowise/blob/main/LICENSE), free to use inside your company.
[Commercial licenses](https://github.com/repowise-dev/repowise/blob/main/docs/business/COMMERCIAL.md) are available.

## Contributing

```bash
git clone https://github.com/repowise-dev/repowise && cd repowise
uv sync --all-packages
uv run pytest tests/unit/
```

Start with the [contributing guide](https://github.com/repowise-dev/repowise/blob/main/.github/CONTRIBUTING.md), or
[explore Repowise with Repowise](https://repowise.dev/repo/repowise-dev/repowise). Questions go to
[Discord](https://discord.gg/cQVpuDB6rh) or [hello@repowise.dev](mailto:hello@repowise.dev).

[All docs](https://github.com/repowise-dev/repowise/blob/main/docs/README.md) · [Every command](https://github.com/repowise-dev/repowise/blob/main/docs/reference/CLI_REFERENCE.md) ·
[Roadmap](https://github.com/repowise-dev/repowise/blob/main/ROADMAP.md) ·
[Changelog](https://github.com/repowise-dev/repowise/blob/main/docs/CHANGELOG.md) · [X](https://x.com/repowisedev)
