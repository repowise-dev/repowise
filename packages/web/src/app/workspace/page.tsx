import { Suspense, type ReactNode } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Layers } from "lucide-react";
import type {
  WorkspaceCoChangeEntry,
  WorkspaceRepoEntry,
} from "@repowise-dev/api-client/types";
import type { JobResponse } from "@/lib/api/types";
import { PageShell } from "@repowise-dev/ui/shared";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import {
  OverviewSection,
  SectionLink,
  RepoRows,
  type RepoRow,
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
import { repoRowsCopy } from "@/components/repos/repo-rows-copy";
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
const COCHANGE_PREVIEW = 5;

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
  const tr = await getTranslations("repoRows");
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
    .map((r) => toRow(r, jobs));
  // Named from the attention order, so a tie never follows the display sort.
  const lowest = lowestRepoHealth(byNeed);
  const order = await getRepoOrder();
  const rows = orderRepositories(
    byNeed,
    order,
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
  // Every figure here is about links between repositories, not all that were found.
  const linksBetween = contracts ? (contracts.links_between_repos ?? contracts.total_links) : null;
  const welcome: WorkspaceWelcomeFacts = {
    name: workspace.workspace_name ?? null,
    repoCount: indexed.length,
    fileCount: totals.files,
    contractLinks: linksBetween,
    topCoChange: topPair
      ? { a: topPair.source_repo, b: topPair.target_repo, sessions: topPair.frequency }
      : null,
    // The ribbon's own figure, so the tour card and the ribbon print one number.
    lowest: lowest ? { name: lowest.name, value: lowest.mark.value } : null,
    notIndexed: repos.filter((r) => statusOf(r) === "needs_index").map((r) => r.alias),
    members: indexed.map((r) => r.alias),
  };

  // Every figure names its unit, and the two contract figures say which is
  // which: matched links here, contracts per type under Connections.
  const lowestStat = lowestHealthStat(lowest, {
    label: t("ribbon.lowestHealth"),
    sub: (low) =>
      t("ribbon.lowestHealthSub", { name: low.name, healthy: low.healthy, scored: low.scored }),
    none: t("ribbon.lowestHealthNone"),
  });
  const ribbon: RibbonStat[] = [
    { ...lowestStat, value: lowest ? t("ribbon.outOfTen", { value: lowestStat.value }) : lowestStat.value },
    {
      label: t("ribbon.hotspots"),
      value: formatNumber(totals.hotspots),
      sub: t("ribbon.hotspotsSub", { count: indexed.length }),
    },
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
      label: t("ribbon.contractLinks"),
      value: linksBetween === null ? "—" : formatNumber(linksBetween),
      // No href: a linked ribbon cell drops its `sub`, and the sentence under
      // the figure is worth more than a second route to the section below,
      // which already carries its own link.
      sub: contracts
        ? t("ribbon.contractLinksSub", { contracts: formatNumber(contracts.total_contracts) })
        : t("ribbon.contractLinksNone"),
    },
  ];

  const attention = attentionSentence(t, byNeed, repos);
  const unregistered = unregisteredNote(t, repos, crossRepo);
  const hasContracts = contracts != null && contracts.total_contracts > 0;
  const hasCoChanges = pairs.length > 0;

  return (
    <PageShell
      title={workspace.workspace_name ?? t("title")}
      icon={<Layers />}
      description={statusLine(t, repos.length, totals.files, byNeed)}
      actions={
        <>
          <Link
            href="/workspace/system-map"
            className="whitespace-nowrap rounded px-1 text-xs font-medium text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
          >
            {t("seeSystemMap")} <span aria-hidden>→</span>
          </Link>
          <SyncButton variant="primary" label={t("syncWorkspace")} />
        </>
      }
    >
      {/* Reads the URL (`?tour=1`), so it sits behind its own boundary. */}
      <Suspense fallback={null}>
        <WorkspaceWelcomeMoment facts={welcome} />
      </Suspense>
      <WorkspaceOverviewSections
        attention={
          (attention || unregistered) && (
            <div
              className="flex max-w-[80ch] flex-col gap-1 text-sm text-[var(--color-text-secondary)] [text-wrap:pretty]"
            >
              {attention && (
                <p className="flex items-baseline gap-2">
                  <span
                    aria-hidden
                    className="h-1.5 w-1.5 shrink-0 translate-y-[-1px] rounded-full bg-[var(--color-warning)]"
                  />
                  <span>{attention}</span>
                </p>
              )}
              {unregistered}
            </div>
          )
        }
        ribbon={<StatRibbon stats={ribbon} LinkComponent={Link} />}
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
        repositories={
          <OverviewSection
            title={t("reposTitle")}
            description={order === "alphabetical" ? t("reposDescriptionByName") : t("reposDescription")}
          >
            <RepoRows
              repos={rows}
              LinkComponent={Link}
              copy={{ ...repoRowsCopy(tr), lineMissing: t("lineMissingWorkspace") }}
              actionsFor={(repo) => rowActions(t, repo, jobs, repos)}
            />
          </OverviewSection>
        }
        connections={
          (hasContracts || hasCoChanges || coChangesFailed) && (
            <ConnectionsSection
              t={t}
              contracts={hasContracts ? contracts : null}
              linksBetween={linksBetween ?? 0}
              pairs={pairs}
              totalPairs={coChanges?.total ?? pairs.length}
              failed={coChangesFailed}
            />
          )
        }
        details={
          <DetailsSection
            t={t}
            symbols={totals.symbols}
            pages={totals.pages}
            root={workspace.workspace_root}
          />
        }
      />
    </PageShell>
  );
}

/** Contracts and co-changes under one heading, each saying what it counts. */
function ConnectionsSection({
  t,
  contracts,
  linksBetween,
  pairs,
  totalPairs,
  failed,
}: {
  t: Translator;
  contracts: { total_contracts: number; by_type: Record<string, number> } | null;
  linksBetween: number;
  pairs: WorkspaceCoChangeEntry[];
  totalPairs: number;
  failed: boolean;
}) {
  const hasCoChanges = pairs.length > 0;
  return (
    <OverviewSection
      title={t("connectionsTitle")}
      description={t("connectionsDescription")}
    >
      {contracts && (
        <div className="flex flex-col gap-2.5">
          <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
            <h3 className="text-sm font-medium text-[var(--color-text-primary)]">
              {t("contractsTitle")}
            </h3>
            <SectionLink href="/workspace/contracts" LinkComponent={Link}>
              {t("viewAllContracts")}
            </SectionLink>
          </div>
          <p className="max-w-[62ch] text-xs leading-relaxed text-[var(--color-text-tertiary)]">
            {t("contractsDescription", {
              contracts: contracts.total_contracts,
              links: linksBetween,
            })}
          </p>
          <ContractTypeCounts byType={contracts.by_type} />
        </div>
      )}
      {failed ? (
        <SectionLoadError
          title={t("coChangesLoadFailedTitle")}
          message={t("coChangesLoadFailed")}
          retryLabel={t("retry")}
        />
      ) : (
        hasCoChanges && (
          <div className={contracts ? "mt-4 flex flex-col gap-2.5" : "flex flex-col gap-2.5"}>
            <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
              <h3 className="text-sm font-medium text-[var(--color-text-primary)]">
                {t("coChangesTitle")}
              </h3>
              <SectionLink href="/workspace/co-changes" LinkComponent={Link}>
                {t("viewAllCoChanges")}
              </SectionLink>
            </div>
            <p className="max-w-[62ch] text-xs leading-relaxed text-[var(--color-text-tertiary)]">
              {pairs.length < totalPairs
                ? t("coChangesDescription", {
                    shown: pairs.length,
                    total: formatNumber(totalPairs),
                  })
                : t("coChangesDescriptionAll")}
            </p>
            <CoChangeTable coChanges={pairs} compact />
          </div>
        )
      )}
    </OverviewSection>
  );
}

/** Index totals, the root path behind a click, and workspace setup. */
function DetailsSection({
  t,
  symbols,
  pages,
  root,
}: {
  t: Translator;
  symbols: number;
  pages: number;
  root: string | null;
}) {
  return (
    <OverviewSection title={t("detailsTitle")}>
      <dl className="m-0 grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
        <dt className="text-[var(--color-text-tertiary)]">{t("detailsSymbols")}</dt>
        <dd className="m-0 tabular-nums text-[var(--color-text-primary)]">
          {formatNumber(symbols)}
        </dd>
        <dt className="text-[var(--color-text-tertiary)]">{t("detailsPages")}</dt>
        <dd className="m-0 tabular-nums text-[var(--color-text-primary)]">
          {formatNumber(pages)}
        </dd>
        {root && (
          <>
            <dt className="text-[var(--color-text-tertiary)]">{t("detailsRoot")}</dt>
            <dd className="m-0 min-w-0">
              {/* Behind a deliberate click: the absolute path carries the
                  local account name, which a screenshot should not. */}
              <details>
                <summary className="w-fit cursor-pointer rounded text-xs text-[var(--color-accent-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]">
                  {t("detailsShowRoot")}
                </summary>
                <p className="mt-1 font-mono text-xs text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
                  {root}
                </p>
              </details>
            </dd>
          </>
        )}
        <dt className="text-[var(--color-text-tertiary)]">{t("detailsSetup")}</dt>
        <dd className="m-0">
          <SectionLink href="/workspace/setup" LinkComponent={Link}>
            {t("detailsSetupLink")}
          </SectionLink>
        </dd>
      </dl>
    </OverviewSection>
  );
}

/**
 * The status line under the workspace name: size, then how current the
 * indexes are. "Current" is said only when every index was compared with its
 * checkout and matched.
 */
function statusLine(t: Translator, repos: number, files: number, rows: RepoRow[]): string {
  // Indexed means an index exists: a re-sync running or failing on top of one
  // does not unindex it. A first index still running or failed does not count.
  const indexed = rows.filter(
    (r) => r.status === "indexed" && !(r.activity && r.fileCount === 0),
  ).length;
  const behind = rows.filter((r) => r.status === "indexed" && r.indexBehind === true).length;
  const allCurrent =
    indexed === repos && rows.every((r) => r.indexBehind === false);
  const state =
    indexed === repos
      ? allCurrent
        ? t("status.allCurrent", { count: repos })
        : behind > 0
          ? t("status.behind", { count: behind })
          : t("status.allIndexed", { count: repos })
      : t("status.someIndexed", { indexed, repos });
  return [
    t("status.scope"),
    t("status.repos", { count: repos }),
    t("status.files", { files }),
    state,
  ].join(" · ");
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
 * One sentence naming what needs doing, or null when nothing does: a healthy
 * workspace has no attention line at all.
 */
function attentionSentence(
  t: Translator,
  rows: RepoRow[],
  repos: WorkspaceRepoEntry[],
): string | null {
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
  // it is said beside anything else worth saying. Alone it is not a reason to
  // interrupt: the status line already stops short of "current".
  if (parts.length === 0) return null;
  const unknown = indexed.filter((r) => r.indexBehind == null).length;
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
