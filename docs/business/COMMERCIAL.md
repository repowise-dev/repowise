# Repowise: Commercial Offering

Repowise is dual-licensed: the core engine is **AGPL-3.0 and free** for individuals,
teams, and companies using it internally; a **commercial license** adds the
enterprise security, compliance, governance, and operations layer, and removes the
AGPL obligations for anyone embedding Repowise in their own product.

This page covers what the open-source distribution includes, what the commercial
license adds, the status of each commercial capability, on-premise deployment and
the pricing models. Specific prices come in a separate proposal.

> **Looking for the open-source feature set?** The [README](../../README.md) and
> [docs/](..) cover everything in the AGPL distribution. This document is about what
> sits *on top* of it commercially.

---

## 1. Who the commercial license is for

The open-source distribution covers the full developer-experience surface: the five
intelligence layers, the ten MCP tools, multi-repo workspaces, the local dashboard,
auto-sync, auto-generated `CLAUDE.md`, and change evidence with local policy and
reports. That is everything an engineer or a team needs to make their AI coding
agents codebase-aware and to account for what lands.

The commercial license is for organizations that need to roll Repowise out **at
scale, in a regulated or security-sensitive environment**:

- Large, long-lived codebases, often multi-language, multi-repo, with deep tribal
  knowledge that walks out the door when senior engineers leave.
- Security and compliance obligations (PCI-DSS, SOC 2, audit trails, SBOMs) that
  demand traceable rationale for architectural change, not just code diffs.
- Platform/security/compliance teams that require SSO, RBAC, audit logging, and
  on-prem or air-gapped deployment before a tool can touch source code.
- Product teams that want to **embed** Repowise intelligence in their own internal
  developer platforms without taking on AGPL obligations.

---

## 2. What ships in open source (AGPL-3.0)

All of the following ship in `pip install repowise` today, free for internal use.

- **[Intelligence layers](../layers/INTELLIGENCE_LAYERS.md)**: graph, git,
  documentation, decisions and [code health](../layers/CODE_HEALTH.md)
  (59 deterministic detectors, a 1 to 10 score per file).
- **No model needed**: every analysis layer and the whole wiki build without an
  LLM or an API key. Model-written prose is opt-in, on your own key or on
  [Ollama](../start/OFFLINE.md). AI review on pull requests is opt-in too.
- **Ten task-shaped MCP tools** for coding agents, plus `list_repos` for
  workspaces ([tools](../agent/MCP_TOOLS.md), [benchmarks](../BENCHMARKS.md)).
- **[Multi-repo workspaces](../scale/WORKSPACES.md)**: API contracts, co-changes
  and package dependencies across repositories.
- **[Agent hooks](../agent/HOOKS.md)**: context that reaches the agent without it
  asking, from the local index.
- **[Auto-sync](../scale/AUTO_SYNC.md)**: git hooks, a file watcher, GitHub and
  GitLab webhooks, and polling.
- **[Local dashboard](../start/DASHBOARD.md)**: the index in your browser, served
  from your machine.
- **[Dead-code detection](../layers/DEAD_CODE.md)**: framework-aware, with a
  confidence on every finding.
- **[Test intelligence](../layers/TEST_INTELLIGENCE.md)**: which tests reach a file
  or a diff, from a coverage report or from the call graph when there is none.
- **[Change evidence](../layers/CHANGES.md) and
  [governance](../layers/REPORTS.md)**: Change Records, components and owners, local
  change policy, reports, and package usage with a CycloneDX 1.6 export.
- **[Scoped tokens](../reference/API_REFERENCE.md#2-authentication) and
  [plugin seams](../reference/PLUGINS.md)**: callers limited to repositories and
  tools, and named places where a plugin can fill in authentication, team
  directory, change metadata, event delivery and report sections.
- **[Privacy](SECURITY_COMPLIANCE.md)**: source stays on your infrastructure and
  raw source is never persisted. [Telemetry](../reference/TELEMETRY.md) is
  anonymous and can be turned off.

---

## 3. First-class language coverage

Repowise parses **31 languages to a full AST** and places **45 on a five-rung
ladder**: 16 at Full tier, 13 at Good, 2 at Partial, 6 at Lightweight and 8 at
Structural. [Language support](../layers/LANGUAGE_SUPPORT.md) says what each rung
gives you and where each language sits.

**Languages are never gated.** Every one ships in the AGPL distribution, and
planned work is on the public [roadmap](../../ROADMAP.md#languages). If you need a
language or framework that is not there, we can build and maintain it for you
(§5.4), and the result still ships to everyone under AGPL.

As an example of Full-tier depth, a **.NET** estate gets project and package
references from `.csproj`, `.sln` and `Directory.Build.props`, ASP.NET, EF Core and
gRPC-dotnet edges, dependency-injection and reflection hints (`InternalsVisibleTo`
included), XML doc comments in the wiki, and HTTP and gRPC contracts.

---

## 4. Commercial capabilities: at a glance

Each commercial row carries one of two statuses: **GA** (generally available
today, on the hosted platform or on your infrastructure as marked) or **set up per
deployment** (scoped with you and set up for your deployment during the pilot).
Sequencing against your procurement timeline is agreed as part of the commercial
proposal, so the items that matter most to you come first.

**Plan names.** **Pro** and **Teams** are the paid plans of the hosted platform at
repowise.dev. A
capability marked "Pro and Teams" is on both plans; one marked "Teams" is on the
Teams plan. Current prices are on
[repowise.dev/pricing](https://www.repowise.dev/pricing).

| Capability | Open Source (AGPL) | Commercial License |
|------------|:------------------:|:------------------:|
| Five foundational intelligence layers plus derived ones (change risk, tests, bug history, security, dead code) | ✅ | ✅ |
| Ten task-shaped MCP tools (plus `list_repos`) | ✅ | ✅ |
| Multi-repo workspaces | ✅ | ✅ |
| Full-tier language support (incl. C# / .NET) | ✅ | ✅ |
| Local dashboard (incl. local security pattern scan) | ✅ | ✅ |
| Auto-sync (hooks, watcher, webhooks) | ✅ | ✅ |
| Auto-generated CLAUDE.md | ✅ | ✅ |
| Test intelligence (coverage ingestion **and** the graph-inferred test map) | ✅ | ✅ |
| Local full-history secret scan (`repowise security scan --history`) | ✅ | ✅ |
| Local CI security gate on a change (`repowise security check`, SARIF output, committed baseline) | ✅ | ✅ |
| Change Records, evidence checklist and suspects | ✅ | ✅ |
| Local change policy in CI (`repowise check`, SARIF / JUnit) | ✅ | ✅ |
| Components, declared vs active owners, component events | ✅ | ✅ |
| Assessment, change evidence and inventory reports | ✅ | ✅ |
| Package usage with CycloneDX 1.6 usage export | ✅ | ✅ |
| Scoped tokens for REST, MCP HTTP and webhooks; plugin seams | ✅ | ✅ |
| Central policy management, org-wide enforcement, approvals and policy audit | — | ✅ *(set up per deployment)* |
| Graph-aware enhanced security scanning | — | ✅ *(GA on hosted)* |
| Language-specific security rulesets | — | ✅ *(set up per deployment)* |
| CVE-aware dependency analysis (KEV / EPSS / priority-scored) | — | ✅ *(GA on hosted)* |
| Usage-aware CVE triage (imports × dead code) | — | ✅ *(GA on hosted)* |
| Function-level reachability triage | — | ✅ *(GA on hosted, per-language coverage)* |
| Hosted secret detection (fingerprint store, incremental re-scans) | — | ✅ *(GA on hosted)* |
| SBOM generation (CycloneDX) + VEX export + diffs | — | ✅ *(GA on hosted)* |
| Compliance reporting (PCI-DSS / SOC 2) | — | ✅ *(GA on hosted, Teams)* |
| Audit trail (in-product + JSON / CSV export + webhook stream) | — | ✅ *(GA on hosted, security surface)* |
| Jira / Confluence integration | — | ✅ *(GA on hosted, Teams)* |
| GitLab.com repositories (connect, add projects, sync on push) | — | ✅ *(GA on hosted)* |
| GitHub Enterprise / Azure DevOps / GitLab self-managed / Bitbucket | — | ✅ *(set up per deployment)* |
| Slack / Teams security alerting (signed webhooks) | — | ✅ *(GA on hosted, Teams)* |
| SAML / OIDC SSO + SCIM | — | ✅ *(set up per deployment)* |
| RBAC + multi-tenant | — | ✅ *(set up per deployment)* |
| Air-gapped install bundle | — | ✅ *(set up per deployment)* |
| Reference HA topology | — | ✅ *(GA on customer infra)* |
| Engineering leader dashboard | — | ✅ *(set up per deployment)* |
| Custom language / framework extensions | — | ✅ *(GA)* |
| Priority support & SLA | — | ✅ *(GA)* |
| IP indemnification + defensive patent grant | — | ✅ *(GA)* |

---

## 5. Commercial capabilities: in detail

### 5.1 Security & Compliance

- **Security scanning layer** *(local pattern scan: GA in open source;
  graph-aware enrichment: GA on hosted)*: on hosted, each finding carries hotspot
  and centrality context, and agents see security state before they edit a file
  through the `get_security` MCP tool and `get_risk`.
- **Language-specific security rulesets** *(set up per deployment)*: checks built on
  each language's framework edges. For .NET they include `[Authorize]` coverage,
  `IConfiguration` secret leakage, EF Core raw SQL, `HttpClient` lifetime and
  `AllowAnonymous` on sensitive routes. Rulesets start focused and grow on
  customer feedback.
- **CVE-aware dependency analysis** *(GA on hosted, Pro and Teams)*: every direct and
  transitive dependency matched against OSV.dev, ranked by CISA KEV, EPSS and fix
  availability, and matched again nightly with in-product notifications.
- **Usage-aware CVE triage** *(GA on hosted, Pro and Teams)*: shows whether your code
  imports the vulnerable package, imports it only from dead code, or never imports
  it, with the import sites. Packages that cannot be mapped are labeled `unknown`.
- **Function-level reachability triage** *(GA on hosted, Pro and Teams)*: checks
  whether the packages or symbols an advisory names are imported. Go works from
  import paths. PyPI, npm and cargo need the advisory and the code to name symbols.
  Other ecosystems stay at package level. Unreachable findings are discounted,
  never hidden.
- **SBOM and VEX export** *(GA on hosted, Pro and Teams)*: a CycloneDX 1.6 SBOM per
  snapshot with license risk, diffs between snapshots, and a VEX document built from
  current triage. SPDX and format conversion are on the extended roadmap.
- **Compliance reporting** *(GA on hosted, Teams)*: **PCI-DSS 4.0** and **SOC 2**
  control-coverage reports with evidence per control and JSON / Markdown export.
  They are coverage signals, not an audit or certification
  ([details](SECURITY_COMPLIANCE.md#6-compliance-posture)).
- **Audit trail** *(GA on hosted for the security surface, Teams)*: an insert-only log
  of security reads and actions by people and agents, with JSON / CSV export and an
  opt-in signed webhook stream. Native Splunk, Datadog and Elastic connectors are on
  the roadmap.
- **Secret detection** *(GA on hosted, Pro and Teams)*: fingerprints and redacted
  previews only, a flag for secrets live at `HEAD`, and incremental re-scans. In open
  source, `repowise security scan --history` walks full git history locally. Showing
  which services reference a leaked secret is on the roadmap.

### 5.2 Workflow Integrations

Connectors not yet on the hosted platform are scoped and set up for your
deployment, sequenced by customer demand; integrations beyond this list are
available on request.

- **Jira** *(GA on hosted, Teams)*: architectural decisions linked to the issues that
  motivated them, mined from commits or added by key, and shown to agents in
  `get_why`. Risk-finding links and auto-comments on issues are on the roadmap.
- **Confluence** *(GA on hosted, Teams)*: publishes the wiki to a space and parent page,
  weekly or on demand. Pages update in place and state the source commit, with a
  warning when they trail the repository head.
- **GitLab.com** *(GA on hosted)*: connect a GitLab account,
  add projects, and keep them current on every push or through polling.
- **GitHub Enterprise / Azure DevOps / GitLab self-managed / Bitbucket** *(set up
  per deployment)*: managed webhooks, a
  PR-comment bot that posts blast-radius and reviewer suggestions, and a
  branch-protection check that blocks merges touching hotspots without a reviewer
  from the ownership list.
- **Slack and Microsoft Teams** *(security alerting GA on hosted, Teams)*: signed
  webhooks, also accepted by Mattermost, for new critical CVEs, live secrets, failed
  scans and overdue rotations. Alerts on hotspot drift, bus factor and stale
  decisions, routed by ownership, are set up per deployment.
- **SAML / OIDC SSO** *(scoped and set up for your deployment)*: Okta, Entra ID,
  Auth0, Google Workspace, generic SAML 2.0.
- **SCIM provisioning** *(scoped and set up for your deployment)*: automatic
  user / group lifecycle.

### 5.3 Engineering Leadership & Governance

The open-source dashboard already shows the underlying signals: ownership, bus
factor, hotspot trends and decision staleness. Everything below is set up per
deployment.

- **Engineering leader dashboard**: trends in bus factor, hotspots, ownership and
  decision staleness, dead code across repositories, and scheduled email digests.
- **Session intelligence harvesting**: decisions made in AI coding sessions, proposed
  to the team knowledge base.
- **Shared team context**: one `CLAUDE.md` backed by the graph and decision layers,
  delivered to every engineer's agent over MCP.
- **Cross-repo intelligence at scale**: hotspots, dead code and ownership across the
  whole estate in central dashboards.
- **Organisation-wide change policy**: central policy management, enforcement across
  repositories, approvals and a policy audit trail. Writing policies and running
  `repowise check` locally or in CI is open source.

<a id="55-enterprise-operations"></a>

### 5.4 Enterprise Operations

- **Role-based access control** *(scoped and set up for your deployment)*: repo-,
  module-, and decision-level permissions; SCIM group mapping.
- **Multi-tenant deployment** *(scoped and set up for your deployment)*: segregate
  engineering orgs / product lines while sharing cross-cutting infrastructure repos.
- **Air-gapped install bundle** *(scoped and set up for your deployment)*: packaged
  install with bundled grammars, embedding model, and optional Ollama runtime for
  fully offline environments.
- **Reference HA topology** *(GA on customer infra; managed scaling tooling set up
  per deployment)*: Postgres-backed metadata store, S3-compatible artefact storage,
  and horizontally scalable MCP servers.
- **Backup & restore tooling** *(set up per deployment)*: point-in-time snapshots of the
  intelligence layers.
- **Priority support & SLA** *(GA)*: named support contact, response-time SLA, and a
  quarterly architecture-review session.
- **Custom language / framework extensions** *(GA)*: bespoke tree-sitter grammars or
  framework edges, packaged and maintained by the Repowise team.
- **IP indemnification** *(GA)*: protection against third-party IP claims related to
  the Repowise software.
- **Defensive patent grant** *(GA)*.

---

## 6. On-Premise Deployment

A self-hosted commercial install runs as a set of containers on your own
infrastructure. The reference topology is Kubernetes-based, but the same containers
run on Nomad or plain Docker; a Helm chart is on the near-term roadmap.

1. **Containerised services**: Repowise API server (FastAPI), indexer workers, and
   dashboard (Next.js), backed by Postgres for metadata and a local vector store (or pgvector) for
   embeddings. An optional Ollama container provides fully-offline LLM use.
2. **Webhook receivers** for GitHub Enterprise / GitLab self-managed / Azure DevOps,
   configured against each tracked repository.
3. **SSO** wired through your existing Entra ID / Okta tenant (per §5.2 availability).
4. **Outbound integrations** (Jira, Confluence, Slack / Teams, per §5.2
   availability) configured via signed service tokens stored in the Repowise secret
   store.
5. **BYOK** for the LLM: your Anthropic / OpenAI enterprise contract, Azure OpenAI in
   your tenant, or fully offline Ollama. The choice can be made per-repository, so
   sensitive repos run fully offline while less sensitive tooling repos use a hosted
   model.

**Topology at a glance:** all Repowise services run inside your VPC or air-gapped
network, backed by Postgres for metadata, a local vector store (or pgvector) for embeddings, and
an in-memory NetworkX graph. The LLM provider and the git server sit alongside
Repowise in the same network boundary; no outbound connectivity is required in
air-gapped mode.

**Indexing:** the graph, git, dead-code and code-health layers build with no LLM
calls (`repowise init --no-prose`). See [scale](../BENCHMARKS.md#scale) for
measured repository sizes. Model-written documentation runs once, scales with
repository size and can run in the background. Later updates are incremental.

---

## 7. Licensing & Pricing

### 7.1 What the commercial license grants

1. **Proprietary modification rights**: modify Repowise source without releasing
   modifications under AGPL.
2. **Embedding rights**: embed Repowise intelligence in your internal tooling and
   developer platforms.
3. **Patent grant**: defensive patent grant covering Repowise's methods and
   algorithms.
4. **IP indemnification**: protection against third-party IP claims.
5. **Support & maintenance**: dedicated engineering support with SLA-backed response
   times.
6. **Update rights**: all updates and new features during the license term.
7. **Audit rights**: right to audit Repowise's security and compliance practices.

### 7.2 Pricing models

Commercial pricing is **flexible across three models**; pick whichever maps best to
your procurement and org structure. Specific figures are provided in a separate
proposal.

| Model | How it scales | Best for |
|-------|---------------|----------|
| **Per-seat** | Priced per engineer with dashboard / API / MCP access. Inactive seats reclaimable. SCIM-managed lifecycle. | Spend tracks headcount; clean alignment with existing dev-tools billing (IDE licences, Copilot, etc.). |
| **Per-repo** | Priced per indexed repository (workspace cross-repo intelligence included). Seats unlimited within the licensed repo set. | The value driver is codebase footprint, not headcount; useful when Repowise is consumed primarily via AI agents and CI rather than human dashboard use. |
| **Enterprise-wide** | Unlimited seats, unlimited repos, all commercial features, on-prem / air-gapped, named support, MFC clause. | Org-wide standardisation. Removes per-repo accounting overhead and aligns with single-procurement contracts. |

All three models include the full set of §5 commercial features; the difference is
purely the scaling dimension. Hybrid arrangements (e.g. enterprise-wide for one
business unit, per-repo elsewhere) are available.

---

## 8. Get in touch

Commercial-proposal requests, scoping questions, and security reviews:

- General / commercial: [hello@repowise.dev](mailto:hello@repowise.dev) ·
  [repowise.dev/#contact](https://www.repowise.dev/#contact)
- Security-specific: [security@repowise.dev](mailto:security@repowise.dev)
