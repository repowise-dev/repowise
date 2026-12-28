import { Suspense, type ReactNode } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Layers } from "lucide-react";
import type { WorkspaceRepoEntry } from "@repowise-dev/api-client/types";
import type { JobResponse } from "@/lib/api/types";
import { PageFrame, PageShell } from "@repowise-dev/ui/shared/page-shell";
import { EmptyState } from "@repowise-dev/ui/shared/empty-state";
import { hasActNow, OverviewSection, type RepoRow } from "@repowise-dev/ui/overview";
import { healthMark } from "@repowise-dev/ui/health/tokens";
import { ACTION_LINK } from "@repowise-dev/ui/shared/link-styles";
import { techName } from "@repowise-dev/ui/zoom/tech-names";
import { orderRepositories } from "@/lib/repo-order";
import { getRepoOrder } from "@/lib/repo-order.server";
import { getWorkspace, getWorkspaceCoChanges } from "@/lib/api/workspace";
import { getWorkspaceActions } from "@/lib/api/actions";
import { listJobs } from "@/lib/api/jobs";
import { ApiClientError } from "@/lib/api/client";
import { SectionLoadError } from "@/components/shared/section-load-error";
import { WorkspaceWelcomeMoment, type WorkspaceWelcomeFacts } from "@/components/welcome/workspace-welcome";
import { RemoveWorkspaceRepoButton, SyncButton } from "./sync-buttons";
import { byAttention, latestJobByRepo, rowAction, statusOf, toRow } from "./repo-state";
import { IndexingProgress } from "./indexing-progress";
import { OverviewBar } from "./overview-bar";
import { getLocale, getTranslations } from "next-intl/server";
import { WorkspaceNextActionsPanel } from "./workspace-next-actions-panel";
import { WorkspaceOverviewView } from "./overview-view";
import { OVERVIEW_ROWS } from "./work-items";

const WORKSPACE_DOCS_HREF =
  "https://github.com/repowise-dev/repowise/blob/main/docs/start/QUICKSTART.md";

export async function generateMetadata(): Promise<Metadata> {
  const t = await getTranslations("views.workspace");
  return { title: t("title") };
}

export const revalidate = 30;

const FOCUS =
  "rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** The minimal translator shape the sentence helpers below need; next-intl's `t` fits. */
type Translator = (key: string, values?: Record<string, string | number>) => string;

/** Pairs read for the welcome, which names the two repositories that change together most. */
const COCHANGE_PAIRS = 5;

/** Recent jobs read for the rows' indexing and failed states. Newest first
 *  across every member, so the latest job per repository is in it unless
 *  this many ran since; then that repository just reads as idle. */
const JOB_WINDOW = 100;

/** A request a server too old to serve it answers 404 to. Not a failure: the
 *  section it feeds is simply not offered. */
const notServed = (r: PromiseSettledResult<unknown>) =>
  r.status === "rejected" && r.reason instanceof ApiClientError && r.reason.status === 404;

/**
 * The workspace overview, for someone coming back to it: what the
 * repositories are together, each one, what changed, then what to do next.
 * This reads the workspace and words its state; `WorkspaceOverviewView` reads
 * the briefing in the browser, where the last visit is kept.
 */
export default async function WorkspaceDashboardPage() {
  const t = await getTranslations("views.workspace");
  const [ws, cc, wa, jb] = await Promise.allSettled([
    getWorkspace(),
    getWorkspaceCoChanges({ limit: COCHANGE_PAIRS }),
    getWorkspaceActions(),
    listJobs({ limit: JOB_WINDOW }),
  ]);

  // A workspace that failed to load is not an empty one: the error boundary
  // says so, with Retry, instead of inviting `repowise init` on a workspace
  // that exists. The layout has already said a refusal (403) once.
  if (ws.status === "rejected") throw ws.reason;
  const workspace = ws.value;
  // A server that predates actions 404s here; the page then leaves them out.
  const actions = wa.status === "fulfilled" ? wa.value : null;
  const actionsFailed = wa.status === "rejected" && !notServed(wa);
  // No jobs read leaves every row idle.
  const jobs = latestJobByRepo(jb.status === "fulfilled" ? jb.value : []);
  const repos = workspace.repos ?? [];
  const contracts = workspace.contract_summary ?? null;

  if (repos.length === 0) {
    return (
      <PageShell
        title={workspace.workspace_name ?? t("title")}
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

  const sum = (of: (r: WorkspaceRepoEntry) => number) => repos.reduce((n, r) => n + of(r), 0);
  const files = sum((r) => r.file_count);

  const byNeed = repos
    .slice()
    .sort(byAttention(jobs))
    .map((r) => toRow(r, jobs, workspace.workspace_root));
  // Named from the attention order, so a tie never follows the display sort.
  const lowest = byNeed.reduce<RepoRow | null>(
    (low, r) => (r.health !== null && (low === null || r.health < low.health!) ? r : low),
    null,
  );
  const rows = orderRepositories(byNeed, await getRepoOrder(), (repo) => repo.name, await getLocale());
  // The file pair that shared the most work sessions: its count is a floor on
  // how often the two repositories changed together (summing pairs would count
  // one session once per file pair). init's cross-repo finding reads the same.
  const pairs = cc.status === "fulfilled" ? (cc.value?.co_changes ?? []) : [];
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
    fileCount: files,
    // Links between repositories, not all that were found.
    contractLinks: contracts ? (contracts.links_between_repos ?? contracts.total_links) : null,
    topCoChange: topPair
      ? { a: topPair.source_repo, b: topPair.target_repo, sessions: topPair.frequency }
      : null,
    lowest: lowest ? { name: lowest.name, value: healthMark(lowest.health!).value } : null,
    notIndexed: repos.filter((r) => statusOf(r) === "needs_index").map((r) => r.alias),
    members: indexed.map((r) => r.alias),
  };

  const attention = attentionSentence(t, byNeed, repos);
  const unregistered = unregisteredNote(t, repos, workspace.cross_repo_summary ?? null);
  // "41 files, main language Go", where the overview page has nothing a person or model wrote.
  const size = (r: WorkspaceRepoEntry) => {
    const files = t("status.files", { files: r.file_count });
    const language = r.top_language && r.top_language !== "unknown" ? techName(r.top_language) : null;
    return language ? t("sizeLine", { language, files }) : files;
  };
  const sizes = new Map(repos.filter((r) => r.overview_written === false).map((r) => [r.alias, size(r)]));
  const repoIds = new Map(repos.map((r) => [r.alias, r.repo_id ?? null]));
  const primary = repos.find((r) => r.is_primary)?.repo_id ?? repos[0]!.repo_id;

  return (
    <>
      <OverviewBar />
      <PageFrame>
        {/* Reads the URL (`?tour=1`), so it sits behind its own boundary. */}
        <Suspense fallback={null}>
          <WorkspaceWelcomeMoment facts={welcome} />
        </Suspense>
        <WorkspaceOverviewView
          name={workspace.workspace_name ?? t("title")}
          seenId={`workspace:${primary ?? workspace.workspace_name ?? ""}`}
          status={statusLine(t, repos.length, files, byNeed)}
          notice={
            (attention || unregistered) && (
              <div className="flex max-w-[72ch] flex-col gap-1 text-xs leading-relaxed text-[var(--color-text-secondary)] [overflow-wrap:anywhere]">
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
          rows={rows.map((repo) => ({
            repo,
            repoId: repo.href ? (repoIds.get(repo.id) ?? null) : null,
            size: sizes.get(repo.id),
          }))}
          first={byNeed.slice(0, OVERVIEW_ROWS).map((r) => r.id)}
          // A repository with nothing to do is synced with the rest, from the heading.
          actions={Object.fromEntries(
            rows
              .filter((row) => rowAction(row) !== "sync")
              .map((row) => [row.id, rowActions(t, row, jobs, repos)]),
          )}
          actNow={actions?.repos.some(hasActNow) ?? false}
          next={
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
          sync={<SyncButton variant="primary" label={t("syncWorkspace")} />}
          footer={
            <div className="flex flex-wrap items-baseline gap-x-5 gap-y-2 border-t border-[var(--color-border-default)] pt-4 text-xs text-[var(--color-text-tertiary)]">
              <Link href="/workspace/setup" className={`${FOCUS} ${ACTION_LINK}`}>
                {t("detailsSetupLink")}
              </Link>
              <span>
                {[
                  t("status.symbols", { symbols: sum((r) => r.symbol_count) }),
                  t("status.pages", { pages: sum((r) => r.page_count) }),
                ].join(" · ")}
              </span>
              {workspace.workspace_root && (
                // Behind a deliberate click: the absolute path carries the
                // local account name, which a screenshot should not.
                <details>
                  <summary className={`${FOCUS} ${ACTION_LINK} w-fit cursor-pointer`}>{t("detailsShowRoot")}</summary>
                  <p className="mt-1 font-mono [overflow-wrap:anywhere]">{workspace.workspace_root}</p>
                </details>
              )}
            </div>
          }
        />
      </PageFrame>
    </>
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
  const routine = verb === "syncNow" || verb === "sync";
  return <SyncButton alias={row.id} label={label} variant={routine ? "text" : "ghost"} />;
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
 * The repo list is read from `.repowise-workspace.yaml` and the links from the
 * persisted artifacts, so a repository the config lost is missing here with
 * its links, and nothing else would say why.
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
