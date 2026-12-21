import { Suspense, type ReactNode } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Layers } from "lucide-react";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { JobResponse } from "@/lib/api/types";
import { PageShell } from "@repowise-dev/ui/shared";
import { PageLede, LedeLink } from "@repowise-dev/ui/shared/page-lede";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import {
  OverviewSection,
  SectionLink,
  RepoRows,
  type RepoRow,
  type RepoRowsCopy,
} from "@repowise-dev/ui/overview";
// Direct path, not the `ui/stats` barrel: that barrel re-exports two
// "use client" modules, which would drag a hydration boundary into this
// server page for a component that has no state.
import { StatRibbon, type RibbonStat } from "@repowise-dev/ui/stats/stat-ribbon";
import { CoChangeTable } from "@repowise-dev/ui/workspace/co-change-table";
import { formatNumber } from "@repowise-dev/ui/lib/format";
import {
  ContractTypeCounts,
  WorkspaceOverviewSections,
  lowestHealthStat,
  lowestRepoHealth,
} from "@repowise-dev/ui/workspace/workspace-overview";
import { orderRepositories } from "@/lib/repo-order";
import { getRepoOrder } from "@/lib/repo-order.server";
import { getWorkspace, getWorkspaceCoChanges } from "@/lib/api/workspace";
import { getWorkspaceActions } from "@/lib/api/actions";
import { listJobs } from "@/lib/api/jobs";
import { ApiClientError } from "@/lib/api/client";
import { SectionLoadError } from "@/components/shared/section-load-error";
import { RemoveWorkspaceRepoButton, SyncButton } from "./sync-buttons";
import { byAttention, latestJobByRepo, rowAction, statusOf, toRow } from "./repo-state";
import { IndexingProgress } from "./indexing-progress";
import { getLocale, getTranslations } from "next-intl/server";
import { WorkspaceNextActionsPanel } from "./workspace-next-actions-panel";
import { workspaceDocFreshness } from "./doc-freshness";
import { WorkspaceWelcomeMoment, type WorkspaceWelcomeFacts } from "@/components/welcome/workspace-welcome";

const WORKSPACE_DOCS_HREF =
  "https://github.com/repowise-dev/repowise/blob/main/docs/start/QUICKSTART.md";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("views.workspace");
  return { title: t("title") };
}

export const revalidate = 30;

/** The minimal translator shape the sentence helpers below need; next-intl's `t` fits. */
type Translator = (key: string, values?: Record<string, string | number>) => string;

/** Co-change rows shown inline. The full list has its own page, and this
 *  figure is never reported as a total, so the cap cannot be read as one. */
const COCHANGE_PREVIEW = 8;

/** Recent jobs read for the rows' indexing and failed states. Newest first
 *  across every member, so the latest job per repository is in it unless
 *  this many ran since; then that repository just reads as idle. */
const JOB_WINDOW = 100;

/** A request a server too old to serve it answers 404 to. Not a failure: the
 *  section it feeds is simply not offered. */
const notServed = (r: PromiseSettledResult<unknown>) =>
  r.status === "rejected" && r.reason instanceof ApiClientError && r.reason.status === 404;

/**
 * The workspace overview.
 *
 * It used to open with five cross-repo `MetricCard`s and put the repositories
 * themselves in a grid of cards underneath, which is the same shape the
 * multi-repo dashboard carried before #1578. Three of those figures were
 * rebuilt rather than restyled:
 *
 *   - "Avg Coverage" averaged per-repo percentages unweighted, so a 50-file
 *     repo at 100% and a 5,000-file repo at 10% reported 55%. Doc freshness
 *     is fresh pages over all pages across the workspace, the share the
 *     single-repo overview reports.
 *   - The cross-repo force-directed graph drew seven nodes and thirteen edges
 *     on a real workspace — a list wearing a canvas — and cost a third request
 *     that swept every repo's sqlite a second time. The system map owns that
 *     view; this page links to it.
 *   - The repo grid became `RepoRows`, so a repository's health leads the row
 *     that decides whether you open it.
 *
 * The section order lives in `WorkspaceOverviewSections`, so every host
 * renders the same page; this file fetches and words it.
 */
export default async function WorkspaceDashboardPage() {
  const t = await getTranslations("views.workspace");
  // One wave, both on the server. The graph section that used to sit here was
  // a client component fetching after mount, which waterfalled a second
  // per-repo sqlite sweep in behind the paint.
  const [ws, cc, wa, jb] = await Promise.allSettled([
    getWorkspace(),
    getWorkspaceCoChanges({ limit: COCHANGE_PREVIEW }),
    getWorkspaceActions(),
    listJobs({ limit: JOB_WINDOW }),
  ]);

  // A workspace that failed to load is not an empty one: the error boundary
  // says so, with Retry, instead of inviting `repowise init` on a workspace
  // that exists. The layout has already said a refusal (403) once.
  if (ws.status === "rejected") throw ws.reason;
  const workspace = ws.value;
  const coChanges = cc.status === "fulfilled" ? cc.value : null;
  const coChangesFailed = cc.status === "rejected" && !notServed(cc);
  // A server that predates actions 404s here; the page then reads as before.
  const actions = wa.status === "fulfilled" ? wa.value : null;
  const actionsFailed = wa.status === "rejected" && !notServed(wa);
  // No jobs read leaves every row idle, which is how the page read before.
  const jobs = latestJobByRepo(jb.status === "fulfilled" ? jb.value : []);
  const repos = workspace.repos ?? [];
  const crossRepo = workspace.cross_repo_summary ?? null;
  const contracts = workspace.contract_summary ?? null;

  if (repos.length === 0) {
    return (
      <PageShell
        title={workspace.workspace_name ?? "Workspace"}
        icon={<Layers />}
        description={t("description")}
      >
        <EmptyState
          title={t("emptyTitle")}
          description={t("emptyDescription")}
          icon={<Layers />}
          action={{ label: t("emptyAction"), href: WORKSPACE_DOCS_HREF }}
        />
      </PageShell>
    );
  }

  const totals = repos.reduce(
    (acc, r) => ({
      files: acc.files + r.file_count,
      symbols: acc.symbols + r.symbol_count,
      pages: acc.pages + r.page_count,
      hotspots: acc.hotspots + r.hotspot_count,
    }),
    { files: 0, symbols: 0, pages: 0, hotspots: 0 },
  );
  const docs = workspaceDocFreshness(repos);
  const docFreshness = docs.pct;

  const byNeed = repos
    .slice()
    .sort(byAttention(jobs))
    .map((r) => toRow(r, jobs, workspace.workspace_root));
  // Named from the attention order, so a tie never follows the display sort.
  const lowest = lowestRepoHealth(byNeed);
  const rows = orderRepositories(
    byNeed,
    await getRepoOrder(),
    (repo) => repo.name,
    await getLocale(),
  );
  // The file pair that shared the most work sessions: its count is a floor on
  // how often the two repositories changed together (summing pairs would count
  // one session once per file pair). init's cross-repo finding reads the same.
  const pairs = coChanges?.co_changes ?? [];
  const topPair = pairs.length
    ? pairs.reduce((best, c) => (c.frequency > best.frequency ? c : best))
    : null;
  // A member whose first index is still running is not indexed yet, for the
  // tour as for the rows.
  const firstIndexRunning = new Set(
    byNeed.filter((r) => r.activity?.kind === "indexing" && r.fileCount === 0).map((r) => r.id),
  );
  const indexed = repos.filter(
    (r) => statusOf(r) === "indexed" && !firstIndexRunning.has(r.alias),
  );
  const welcome: WorkspaceWelcomeFacts = {
    name: workspace.workspace_name ?? null,
    repoCount: indexed.length,
    fileCount: totals.files,
    contractLinks: contracts?.total_links ?? null,
    topCoChange: topPair
      ? { a: topPair.source_repo, b: topPair.target_repo, sessions: topPair.frequency }
      : null,
    // The ribbon's own figure, so the tour card and the ribbon print one number.
    lowest: lowest ? { name: lowest.name, value: lowest.mark.value } : null,
    notIndexed: repos.filter((r) => statusOf(r) === "needs_index").map((r) => r.alias),
    members: indexed.map((r) => r.alias),
  };

  // Files and symbols are not here: the lede sentence above already says
  // both, and the ribbon is for the signals that cut across repositories.
  const ribbon: RibbonStat[] = [
    lowestHealthStat(lowest, {
      label: t("ribbon.lowestHealth"),
      sub: (low) =>
        t("ribbon.lowestHealthSub", { name: low.name, healthy: low.healthy, scored: low.scored }),
      none: t("ribbon.lowestHealthNone"),
    }),
    {
      label: t("ribbon.docFreshness"),
      value: docFreshness === null ? "—" : `${docFreshness}%`,
      sub:
        docFreshness === null
          ? t("ribbon.docFreshnessNoPages")
          : t("ribbon.docFreshnessSub", {
              fresh: formatNumber(docs.fresh),
              pages: formatNumber(docs.pages),
            }),
    },
    {
      label: t("ribbon.hotspots"),
      value: formatNumber(totals.hotspots),
      sub: t("ribbon.hotspotsSub"),
    },
    {
      label: t("ribbon.contractLinks"),
      value: contracts ? formatNumber(contracts.total_links) : "—",
      // No href: a linked ribbon cell drops its `sub`, and the sentence under
      // the figure is worth more than a second route to the section below,
      // which already carries its own link.
      sub: contracts ? t("ribbon.contractLinksSub") : t("ribbon.contractLinksNone"),
    },
  ];

  return (
    <PageShell
      title={workspace.workspace_name ?? "Workspace"}
      icon={<Layers />}
      description={t("description")}
      actions={<SyncButton variant="primary" label={t("syncWorkspace")} />}
    >
      {/* Reads the URL (`?tour=1`), so it sits behind its own boundary. */}
      <Suspense fallback={null}>
        <WorkspaceWelcomeMoment facts={welcome} />
      </Suspense>
      <WorkspaceOverviewSections
        lede={
          <PageLede
            label={t("ledeLabel")}
            value={String(repos.length)}
            unit={t("ledeUnit")}
            layout="beside"
            action={
              <LedeLink href="/workspace/system-map" LinkComponent={Link}>
                {t("seeSystemMap")}
              </LedeLink>
            }
          >
            <p>
              {t("ledeSentence", {
                files: formatNumber(totals.files),
                symbols: formatNumber(totals.symbols),
                pages:
                  totals.pages > 0
                    ? t("ledePagesWith", { pages: formatNumber(totals.pages) })
                    : "",
              })}{" "}
              {workspace.workspace_root &&
                t.rich("ledeRootedAt", {
                  root: (chunks) => (
                    <span className="font-mono text-[var(--color-text-tertiary)] [overflow-wrap:anywhere]">
                      {chunks}
                    </span>
                  ),
                  path: workspace.workspace_root,
                })}
            </p>
            <p>{attentionSentence(t, byNeed, repos)}</p>
            {unregisteredNote(t, repos, crossRepo)}
          </PageLede>
        }
        ribbon={<StatRibbon stats={ribbon} LinkComponent={Link} />}
        repositories={
          <OverviewSection
            title={t("reposTitle")}
            description={t("reposDescription")}
          >
            <RepoRows
              repos={rows}
              LinkComponent={Link}
              copy={rowsCopy(t)}
              actionsFor={(repo) => rowActions(t, repo, jobs, repos)}
            />
          </OverviewSection>
        }
        nextActions={
          actions ? (
            <WorkspaceNextActionsPanel data={actions} />
          ) : (
            actionsFailed && (
              <OverviewSection title={t("next.title")}>
                <SectionLoadError
                  title={t("next.loadFailedTitle")}
                  message={t("next.loadFailed")}
                  retryLabel={t("retry")}
                />
              </OverviewSection>
            )
          )
        }
        contracts={
          contracts && contracts.total_contracts > 0 && (
            <OverviewSection
              title={t("contractsTitle")}
              description={t("contractsDescription")}
              action={
                <SectionLink href="/workspace/contracts" LinkComponent={Link}>
                  {t("viewAllContracts")}
                </SectionLink>
              }
            >
              <ContractTypeCounts byType={contracts.by_type} />
            </OverviewSection>
          )
        }
        coChanges={
          coChangesFailed ? (
            <OverviewSection title={t("coChangesTitle")}>
              <SectionLoadError
                title={t("coChangesLoadFailedTitle")}
                message={t("coChangesLoadFailed")}
                retryLabel={t("retry")}
              />
            </OverviewSection>
          ) : (
            coChanges && coChanges.co_changes.length > 0 && (
            <OverviewSection
              title={t("coChangesTitle")}
              description={t("coChangesDescription")}
              action={
                <SectionLink href="/workspace/co-changes" LinkComponent={Link}>
                  {t("viewAllCoChanges")}
                </SectionLink>
              }
            >
              <CoChangeTable coChanges={coChanges.co_changes} compact />
            </OverviewSection>
            )
          )
        }
      />
    </PageShell>
  );
}

/** The rows' words in the active locale. */
function rowsCopy(t: Translator): Partial<RepoRowsCopy> {
  return {
    health: t("row.health"),
    noHealth: t("row.noHealth"),
    files: (count) => t("row.files", { count }),
    docsFresh: (pct, pages) => t("row.docsFresh", { pct, pages }),
    hotspots: (count) => t("row.hotspots", { count }),
    unusedExports: (count) => t("row.unusedExports", { count }),
    synced: (time) => t("row.synced", { time }),
    syncedAt: (time, commit) => t("row.syncedAt", { time, commit }),
    markMissing: t("row.markMissing"),
    markNeedsIndex: t("row.markNeedsIndex"),
    markIndexing: t("row.markIndexing"),
    markFailed: t("row.markFailed"),
    markBehind: t("row.markBehind"),
    lineNeedsIndex: t("row.lineNeedsIndex"),
    lineMissing: t("row.lineMissing"),
    lineIndexing: t("row.lineIndexing"),
    lineFailed: (reason) =>
      reason ? t("row.lineFailedReason", { reason }) : t("row.lineFailed"),
  };
}

/** One row's action: the verb its state calls for, never a sync on a repository that is not there. */
function rowActions(
  t: Translator,
  row: RepoRow,
  jobs: ReadonlyMap<string, JobResponse>,
  repos: WorkspaceRepoEntry[],
): ReactNode {
  const verb = rowAction(row);
  if (verb === "remove") return <RemoveWorkspaceRepoButton alias={row.id} repoName={row.name} />;
  if (verb === "progress") {
    const repoId = repos.find((r) => r.alias === row.id)?.repo_id;
    const job = repoId ? jobs.get(repoId) : undefined;
    return job ? <IndexingProgress job={job} /> : null;
  }
  const label = {
    indexNow: t("indexNow"),
    retry: t("retryIndex"),
    syncNow: t("syncNow"),
    sync: t("sync"),
  }[verb];
  return <SyncButton alias={row.id} label={label} />;
}

/**
 * One sentence naming what needs doing, or confirming nothing does. "Nothing"
 * is said only of what was checked: an index whose checkout could not be
 * compared is left out of the claim rather than counted as current.
 */
function attentionSentence(
  t: Translator,
  rows: RepoRow[],
  repos: WorkspaceRepoEntry[],
): string {
  const names = (list: RepoRow[]) =>
    list.length <= 3
      ? list.map((r) => r.name).join(", ")
      : t("attention.andMore", {
          list: list
            .slice(0, 3)
            .map((r) => r.name)
            .join(", "),
          count: list.length - 3,
        });
  const say = (key: string, list: RepoRow[]) => {
    if (list.length > 0) parts.push(t(key, { count: list.length, names: names(list) }));
  };

  const parts: string[] = [];
  say(
    "attention.needsIndex",
    rows.filter((r) => r.status === "needs_index" && !r.activity),
  );
  say("attention.missing", rows.filter((r) => r.status === "missing_dir"));
  say("attention.indexing", rows.filter((r) => r.activity?.kind === "indexing"));
  say("attention.failed", rows.filter((r) => r.activity?.kind === "failed"));
  const indexed = rows.filter((r) => r.status === "indexed" && !r.activity);
  say("attention.behind", indexed.filter((r) => r.indexBehind === true));
  const docsSkipped = new Set(repos.filter((r) => r.docs_skip_reason).map((r) => r.alias));
  say("attention.docsSkipped", rows.filter((r) => docsSkipped.has(r.id)));

  // An index that could not be compared is never counted as current, and
  // it is said whatever else the sentence says.
  const unknown = indexed.filter((r) => r.indexBehind == null).length;
  if (parts.length === 0) {
    return unknown === 0
      ? t("attention.none")
      : t("attention.noneUnknown", { count: unknown });
  }
  const sentence = t("attention.suffix", { parts: parts.join("; ") });
  return unknown === 0 ? sentence : `${sentence} ${t("attention.unknown", { count: unknown })}`;
}

/**
 * Name repositories the cross-repo artifacts cover but the config no longer
 * registers.
 *
 * The two halves of this page come from different sources: the repo list is
 * read from `.repowise-workspace.yaml` while every cross-repo figure is folded
 * out of the persisted artifacts. When the config loses a repo, the page shows
 * a small repo count directly above figures spanning more of them, and nothing
 * says why. Saying it is cheap; the disagreement is itself the signal.
 */
function unregisteredNote(
  t: Translator,
  repos: WorkspaceRepoEntry[],
  crossRepo: { top_connections: Array<{ repos: string[] }> } | null,
): ReactNode {
  if (!crossRepo) return null;
  const registered = new Set(repos.map((r) => r.alias));
  const seen = new Set<string>();
  for (const c of crossRepo.top_connections) {
    for (const alias of c.repos) {
      if (!registered.has(alias)) seen.add(alias);
    }
  }
  if (seen.size === 0) return null;
  const names = [...seen].sort();
  return (
    <p>
      {t("unregisteredNote", { count: names.length, names: names.join(", ") })}
    </p>
  );
}
