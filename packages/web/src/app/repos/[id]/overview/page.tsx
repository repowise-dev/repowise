import type { Metadata } from "next";
import { ReviewNudgeHost } from "@/components/review/review-nudge-host";
import { notFound } from "next/navigation";
import { getTranslations } from "next-intl/server";
import Link from "next/link";
import { getOverviewSummary } from "@/lib/api/overview";
import { ApiClientError } from "@/lib/api/client";
import { PageFrame } from "@repowise-dev/ui/shared/page-shell";
import { getActions } from "@/lib/api/actions";
import { listBlastRadiusChanges } from "@/lib/api/blast-radius";
import type { ChangeCandidatesResponse } from "@repowise-dev/types/blast-radius";
import { getProviders } from "@/lib/api/providers";
import { getCommitHealthSummary } from "@/lib/api/git";
import { PageReleaseNotice } from "@/components/layout/release-notice";
import { NextStepHost } from "@/components/overview/next-step-host";
import { syncStepOpen } from "@/components/setup/setup-rows";
import { overviewAskSuggestions } from "@/lib/overview-ask";
import { FirstIndexExperience } from "@/components/repos/first-index-experience";
import { QuickActionsWrapper } from "@/components/dashboard/quick-actions-wrapper";
import { AskAnythingRow } from "@/components/overview/ask-anything-row";
import { NextActionsPanel, NextActionsUnavailable } from "@/components/overview/next-actions-panel";
import { Callout } from "@repowise-dev/ui/shared/callout";
import { SinceYouLooked } from "@/components/overview/since-you-looked";
import { PublishOverviewSection } from "@/components/hosted/publish";
import { WelcomeMoment } from "@/components/welcome/welcome-moment";
import { welcomeFigures } from "@/lib/welcome-moment";
import { overviewBodyCopy, overviewRelativeTime } from "./overview-copy";
import {
  hasActNow,
  indexFreshness,
  OverviewBody,
  RepoIdentityHeader,
  remoteWebUrl,
  weekStart,
  type OverviewRoutes,
  type RepoIdentityMeta,
} from "@repowise-dev/ui/overview";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { formatDateTime, formatLOC } from "@repowise-dev/ui/lib/format";

export const metadata: Metadata = { title: "Overview" };

interface Props {
  params: Promise<{ id: string }>;
  /** A deep link into "Do next": `?horizon=quarter&actions=all#do-next`. */
  searchParams?: Promise<{ horizon?: string | string[]; actions?: string | string[] }>;
}

/**
 * The current-change list, if it answers within the page's budget. A warm list
 * takes a few hundred milliseconds; a cold one (seconds) falls back to the
 * client's read after paint. Answering here means the row is in the first
 * paint or absent from it, so the snapshot under it never jumps.
 */
const CURRENT_CHANGE_BUDGET_MS = 600;

async function currentChangeWithin(id: string): Promise<ChangeCandidatesResponse | null | undefined> {
  const timeout = new Promise<undefined>((resolve) => setTimeout(() => resolve(undefined), CURRENT_CHANGE_BUDGET_MS));
  return Promise.race([listBlastRadiusChanges(id, { warm: false }).catch(() => null), timeout]);
}

/** Marks an actions read that failed, as distinct from a server without actions. */
const FAILED = "failed" as const;

async function safeFetch<T>(fn: () => Promise<T>): Promise<T | null> {
  try {
    return await fn();
  } catch {
    return null;
  }
}

/**
 * The header's chips: where the repository lives (its remote; the checkout's
 * path only as a tooltip, so a screen share never shows a home directory),
 * language, branch, head commit, size and last sync.
 */
function identityMeta(
  summary: OverviewSummaryResponse,
  totalNloc: number | null,
  lastActivityAt: string | null | undefined,
  t: (key: string, values?: Record<string, string>) => string,
  relativeTime: (iso: string) => string,
): RepoIdentityMeta[] {
  const meta: RepoIdentityMeta[] = [];
  const remote = remoteWebUrl(summary.repo.remote_url);
  meta.push(
    remote
      ? { label: remote.label, href: remote.href, title: summary.repo.local_path, mono: true }
      : { label: t("identity.localOnly"), title: summary.repo.local_path },
  );
  const primaryLanguage = summary.languages[0]?.language;
  if (primaryLanguage) meta.push({ label: primaryLanguage, dot: true });
  meta.push({ label: summary.repo.default_branch, mono: true });
  if (summary.repo.head_commit) {
    meta.push({
      label: summary.repo.head_commit.slice(0, 7),
      mono: true,
      title: t("identity.indexedCommit"),
    });
  }
  // Quiet in the normal state; a behind index gets the notice under the header instead.
  if (indexFreshness(summary.repo) === "current") meta.push({ label: t("identity.current") });
  if (totalNloc != null) {
    meta.push({ label: t("identity.lines", { lines: formatLOC(totalNloc) }), mono: true });
  }
  if (lastActivityAt) {
    meta.push({
      label: t("identity.synced", { when: relativeTime(lastActivityAt) }),
      title: formatDateTime(lastActivityAt),
    });
  }
  return meta;
}

/**
 * The local dashboard's repo Overview.
 *
 * Everything this file does is host-specific: fetch on the server, resolve the
 * `/repos/{id}` route shape, and supply the two panels only the local app has
 * (reindex actions in the header, the ask box). The page itself — what it
 * says, in what order — is `OverviewBody` in the ui package, shared with
 * hosted so a new signal lands on both surfaces at once instead of being added
 * twice and drifting.
 */
export default async function OverviewPage({ params, searchParams }: Props) {
  const { id } = await params;
  const query = (await searchParams) ?? {};
  const one = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);
  const horizonParam = one(query.horizon);
  const deepHorizon = horizonParam === "week" || horizonParam === "quarter" ? horizonParam : undefined;
  const deepExpanded = one(query.actions) === "all";

  // Every fetch the page needs, in one wave, on the server. Nothing below
  // renders client-side: this is a static read, so a hydration boundary would
  // only buy a slower first paint and worse indexability.
  const now = new Date();
  const since = new Date(weekStart(now)).toISOString();
  const [summary, providers, actions, week, changes] = await Promise.all([
    // Only a 404 means the repo is gone; any other failure reaches the route
    // error boundary instead of reading as "not found".
    getOverviewSummary(id).catch((err: unknown) => {
      if (err instanceof ApiClientError && err.status === 404) return null;
      throw err;
    }),
    safeFetch(() => getProviders()),
    // A 404 is a server that predates actions (the attention areas stand in);
    // any other failure is said as such, never shown as an empty list.
    getActions(id).catch((err: unknown) =>
      err instanceof ApiClientError && err.status === 404 ? null : FAILED,
    ),
    // The change line's findings: the Commits page's summary for
    // its "week" window, the same window the line's health trend reads.
    safeFetch(() => getCommitHealthSummary(id, { since })),
    currentChangeWithin(id),
  ]);
  if (!summary) notFound();

  const tOverview = await getTranslations("overview");
  const { repo, stats, health, sync } = summary;
  const isFresh = stats.file_count === 0;
  const base = `/repos/${id}`;
  const totalNloc = stats.total_nloc ?? null;
  const lastActivityAt = sync.last_sync_at ?? sync.last_resync_at ?? health.last_indexed_at;

  // ── Identity ───────────────────────────────────────────────────────────
  const meta = identityMeta(
    summary,
    totalNloc,
    lastActivityAt,
    tOverview,
    await overviewRelativeTime(),
  );

  // Priced by the server; no rates means the dialog shows no estimate.
  const active = providers?.active;
  const costPer1k =
    active?.input_cost_per_1k != null && active.output_cost_per_1k != null
      ? { input: active.input_cost_per_1k, output: active.output_cost_per_1k }
      : null;

  const quickActions = isFresh ? null : (
    <QuickActionsWrapper
      variant="header"
      repoId={id}
      repoName={repo.name}
      pageCount={sync.page_count || stats.file_count}
      modelName={providers?.active.model ?? sync.last_sync_model ?? ""}
      costPer1k={costPer1k}
      lastSyncAt={sync.last_sync_at}
      lastResyncAt={sync.last_resync_at}
    />
  );
  // Behind HEAD: the warning leads, with Sync beside it rather than across the header.
  const behind = !isFresh && indexFreshness(repo) === "behind";
  const header = (
    <RepoIdentityHeader
      name={repo.name}
      owner={repo.owner}
      remoteUrl={repo.remote_url}
      meta={isFresh ? [] : meta}
      actions={behind ? null : quickActions}
      notice={
        behind ? (
          <Callout tone="warning" label={tOverview("identity.behindLabel")} action={quickActions}>
            {tOverview("identity.behind", {
              indexed: (repo.head_commit ?? "").slice(0, 7),
              live: (repo.live_head ?? "").slice(0, 7),
            })}
          </Callout>
        ) : null
      }
    />
  );

  if (isFresh) {
    return (
      <PageFrame>
        {header}
        <FirstIndexExperience repoId={id} repoName={repo.name} />
      </PageFrame>
    );
  }

  // Coupling and the language graph take the shared defaults; `chat` is absent
  // because this app answers that need with the ask box below instead of a
  // route.
  const routes: OverviewRoutes = { base, costs: `${base}/costs`, report: `${base}/report` };
  // Setup's open steps are this view's week `improve_signal` rows (the server
  // builds Setup's list from the same actions view), so the docs step is read
  // here. Waiting on /setup instead held the whole page on its CLI probe, which
  // takes tens of seconds whenever its cache has expired.
  const view = actions === FAILED ? null : actions;
  const setupActions = view?.horizons.week?.actions ?? [];
  const docsStepOpen = setupActions.some(
    (a) => a.tier === "improve_signal" && a.rule === "docs_model_ready",
  );

  return (
    <OverviewBody
      summary={summary}
      routes={routes}
      week={week}
      snapshotPrompts={{
        // Optional steps on the figure each would fill; Setup's rows carry their ids as anchors.
        tests: { label: tOverview("snapshot.addCoverage"), href: `${base}/settings/setup#coverage` },
        ...(docsStepOpen
          ? {
              docs: {
                label: tOverview(stats.doc_prose_page_count ? "snapshot.writeRest" : "snapshot.writeDocs"),
                href: `${base}/settings/setup#model`,
              },
            }
          : {}),
      }}
      now={now}
      LinkComponent={Link}
      copy={await overviewBodyCopy()}
      actNow={hasActNow(view)}
      slots={{
        header: (
          <>
            {header}
            <PageReleaseNotice page="overview" />
            {/* A dialog: renders in a portal, so its slot here is only a mount point. */}
            <WelcomeMoment
              repoId={id}
              repoName={repo.name}
              fileCount={stats.file_count}
              figures={welcomeFigures(summary)}
              hotspotPath={summary.top_hotspots[0]?.file_path ?? null}
              worstPath={health.worst_performer_path}
              decisionTitle={summary.recent_decisions[0]?.title ?? null}
            />
          </>
        ),
        // The change in progress leads, right under the identity.
        currentChange: <ReviewNudgeHost repoId={id} initial={changes} />,
        // Asking comes after the briefing and "Do next", once the reader has met something to ask about.
        ask: <AskAnythingRow repoId={id} suggestions={overviewAskSuggestions(summary, tOverview, repo.name)} />,
        // A returning reader gets what changed since their last visit in
        // place of the seven-day line; a first visit keeps the line too.
        change: (weekLine, weekData) => <SinceYouLooked repoId={id} weekLine={weekLine} week={weekData} />,
        nextStep: (
          <NextStepHost
            repoId={id}
            repoName={repo.name}
            hotspotPath={summary.top_hotspots[0]?.file_path ?? null}
            first={
              view?.setup
                ? {
                    setup: view.setup,
                    syncOpen: syncStepOpen(setupActions),
                    indexUpToDate: indexFreshness(repo) === "current",
                  }
                : null
            }
          />
        ),
        // Optional, so last: outside the working sequence.
        trailing: <PublishOverviewSection repoId={id} />,
        // A server that predates actions returns 404; the page then keeps the
        // attention areas in their old place rather than showing an empty list.
        actions:
          actions === FAILED ? (
            <NextActionsUnavailable />
          ) : actions ? (
            <NextActionsPanel repoId={id} data={actions} horizon={deepHorizon} expanded={deepExpanded} />
          ) : undefined,
      }}
    />
  );
}
