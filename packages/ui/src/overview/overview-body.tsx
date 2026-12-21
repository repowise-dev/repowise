import * as React from "react";
import type { PeriodHealthSummaryResponse, WinsResponse } from "@repowise-dev/types/history";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { formatNumber } from "../lib/format";
import { fileEntityPath } from "../shared/entity";
import { PageFrame } from "../shared/page-shell";
import { AttentionSection, type AttentionSectionCopy } from "./attention-section";
import type { CommitRow } from "./activity-lists";
import type { ChangeLineCopy } from "./change-line";
import { ExploreCards } from "./explore-cards";
import type { HealthLedeCopy } from "./health-lede";
import { HotspotTable } from "./hotspot-table";
import {
  buildExplore,
  buildExploreCards,
  resolveOverviewRoutes,
  type OverviewModelCopy,
  type OverviewRoutes,
} from "./overview-model";
import { OverviewSection, SectionLink } from "./section";
import { buildSnapshotFigures, Snapshot, type SnapshotCopy, type SnapshotPrompts } from "./snapshot";
import { weekChange, WeekChangeLine, type WeekChange, type WeekChangeCopy } from "./week-change";

/** Hotspot rows shown before deferring to Code Health. */
const HOTSPOT_ROWS = 5;

/** Explore doors the snapshot already opens, left out of Explore so each page has one door. */
const IN_SNAPSHOT = new Set(["code-health", "contributors", "tests"]);

export interface OverviewBodySlots {
  /** The identity header. Each host builds its own: OSS carries reindex
   *  actions, hosted carries a snapshot chip, and neither is expressible as a
   *  prop of the other. */
  header?: React.ReactNode;
  /** Under the setup step, above the ask box. Hosted puts its MCP connect card here. */
  afterReads?: React.ReactNode;
  /** @deprecated Ignored: ownership is a snapshot figure. */
  posture?: React.ReactNode;
  /** @deprecated Ignored: the report's Start here stays on the report page;
   *  "Do next" is the Overview's one work list. */
  startHere?: React.ReactNode;
  /** What changed, under the snapshot. Called with the seven-day line the
   *  page would render, so a host can keep it, replace it or show it beside
   *  its own (OSS: the "since you looked" briefing replaces it for a
   *  returning reader). Omitted, the line renders alone. The second
   *  argument is the line's data, so a host can fold the figures into its
   *  own block instead of stacking two "last 7 days" blocks. */
  change?: ((weekLine: React.ReactNode, week: WeekChange) => React.ReactNode) | undefined;
  /** The one next setup step (connect an agent, write docs with a model),
   *  directly under the change line. The host renders nothing once every
   *  step is done. */
  nextStep?: React.ReactNode;
  /** A section after the work list. Hosted's index-coverage panel, OSS's
   *  publish panel. */
  beforeExplore?: React.ReactNode;
  /** The ask box, under the setup step. Omitted where the host routes to a
   *  chat page from Explore instead. */
  ask?: React.ReactNode;
  /** The "Do next" list, bound to the host's routes and write path: the
   *  page's one work list. When present the per-detector areas fold into an
   *  inventory lower down; when absent (a host not yet serving actions) the
   *  areas take its place. */
  actions?: React.ReactNode;
  /** What got better recently, directly under "Do next". Omitted, nothing
   *  renders in its place. */
  wins?: React.ReactNode;
}

export interface OverviewBodyProps {
  summary: OverviewSummaryResponse;
  routes: OverviewRoutes;
  /**
   * The commit health summary for the last seven days (the Commits page's
   * `/commits/health-summary` for the same window), for the change line's
   * findings resolved and added. Omitted, the line reports the health trend
   * alone.
   */
  week?: PeriodHealthSummaryResponse | null | undefined;
  /** @deprecated Ignored: the week's biggest cleanup is named on the Commits page, not the Overview. */
  weekWins?: WinsResponse | null | undefined;
  /** Optional setup steps shown on the figure each would fill. */
  snapshotPrompts?: SnapshotPrompts | undefined;
  /**
   * The clock the seven-day window is measured from. Defaults to the newest
   * health snapshot, so a render cached and hydrated later reads the same
   * window; a host fetching `week` for "now" passes the same clock here.
   */
  now?: Date | undefined;
  /**
   * The wall clock, from a host whose `now` is an index time. When the window
   * ended before today the line names its day ("7 days to Oct 24") instead of
   * "Last 7 days". Pass it only after hydration: a cached render would differ.
   */
  today?: Date | undefined;
  /** @deprecated Ignored; recent commits live on the Commits page. */
  commits?: CommitRow[];
  /** @deprecated Ignored; size figures live on the Stats page. */
  totalNloc?: number | null;
  LinkComponent?: React.ElementType;
  slots?: OverviewBodySlots;
  /** Section titles and labels. English by default. */
  copy?: Partial<OverviewBodyCopy>;
}

export interface OverviewBodyCopy {
  exploreTitle: string;
  exploreMore: string;
  /** Forwarded to the children; each falls back to its own English. */
  snapshot?: Partial<SnapshotCopy> | undefined;
  week?: Partial<WeekChangeCopy> | undefined;
  /** @deprecated Ignored: the snapshot replaced the health lede. */
  healthLede?: Partial<HealthLedeCopy> | undefined;
  /** @deprecated Ignored: the seven-day line replaced the change line. */
  changeLine?: Partial<ChangeLineCopy> | undefined;
  /** Rows the model builds: explore cards and further doors. */
  model?: Partial<OverviewModelCopy> | undefined;
  attention?: Partial<AttentionSectionCopy> | undefined;
}

/** The newest health snapshot's time, or the epoch when there is none (the line then reads as a first week). */
function newestSnapshot(summary: OverviewSummaryResponse): Date {
  const times = summary.health.history.map((p) => (p.taken_at ? Date.parse(p.taken_at) : NaN));
  const newest = Math.max(0, ...times.filter(Number.isFinite));
  return new Date(newest);
}

export const OVERVIEW_BODY_COPY: OverviewBodyCopy = {
  exploreTitle: "Explore this codebase",
  exploreMore: "Also",
};

/**
 * The repo Overview, once its data has arrived.
 *
 * Renders only — no fetching, no hooks, no host imports. That is what lets OSS
 * call it from a server component and hosted call it from inside a `"use
 * client"` SWR tree, which was the reason the two pages had been copies of
 * each other rather than one component: hosted cannot be a server component
 * (its payload arrives through SWR, and private snapshots have no server-side
 * token), so anything that fetches cannot be shared, and anything that does
 * not fetch can.
 *
 * In reading order: where the codebase stands (the snapshot), what moved in
 * the last seven days, the next setup step while one is open, the ask box,
 * the one work list ("Do next"), and doors into the pages that own each
 * subject. Anything a deeper page already shows in full is a link rather than
 * a copy here.
 */
export function OverviewBody({
  summary,
  routes,
  week,
  snapshotPrompts,
  now,
  today,
  LinkComponent,
  slots = {},
  copy,
}: OverviewBodyProps) {
  const c = { ...OVERVIEW_BODY_COPY, ...copy };
  const resolved = resolveOverviewRoutes(routes);
  const { base } = resolved;
  const { stats } = summary;

  const figures = buildSnapshotFigures(
    summary,
    { base, tests: resolved.tests, security: resolved.security },
    c.snapshot,
    snapshotPrompts,
  );
  const cards = buildExploreCards(summary, routes, c.model).filter((card) => !IN_SNAPSHOT.has(card.key));
  const carded = new Set(cards.map((card) => card.key));
  const moreDoors = buildExplore(summary, routes, c.model).filter(
    (e) => !carded.has(e.key) && !IN_SNAPSHOT.has(e.key),
  );

  // The week's biggest single cleanup stays on the Commits page; the Overview
  // line carries the scores and findings only.
  const weekData = weekChange(summary, week, null, now ?? newestSnapshot(summary));
  const weekLine = (
    <WeekChangeLine
      change={weekData}
      winHref={(sha) => `${base}/commits?commit=${sha}`}
      LinkComponent={LinkComponent}
      copy={c.week}
      today={today}
    />
  );

  return (
    <PageFrame>
      {slots.header}

      <div className="flex flex-col gap-4">
        <Snapshot
          summary={summary}
          figures={figures}
          healthHref={`${base}/code-health`}
          reportHref={resolved.report}
          LinkComponent={LinkComponent}
          copy={c.snapshot}
        />
        {slots.change ? slots.change(weekLine, weekData) : weekLine}
      </div>

      {slots.nextStep}

      {slots.afterReads}

      {slots.ask}

      {slots.actions ?? (
        <AttentionSection
          summary={summary}
          base={base}
          LinkComponent={LinkComponent}
          copy={c.attention}
        />
      )}

      {slots.wins}

      {/* A host without actions keeps the hotspot table: with "Do next", its
          files arrive as fragile-file and bug-fix concentration actions with
          the reason attached, and a second "riskiest files" list would
          disagree with Code Health's. */}
      {!slots.actions && summary.top_hotspots.length > 0 && (
        <OverviewSection
          title="Where the risk concentrates"
          description="Ranked by prior bug fixes and change frequency, mined from full git history rather than from the code alone."
          action={
            <SectionLink href={`${base}/code-health`} LinkComponent={LinkComponent}>
              {`All ${formatNumber(stats.hotspot_count)} hotspots`}
            </SectionLink>
          }
        >
          <HotspotTable
            hotspots={summary.top_hotspots.slice(0, HOTSPOT_ROWS)}
            hrefFor={(path) => fileEntityPath(base, path)}
            LinkComponent={LinkComponent}
          />
        </OverviewSection>
      )}

      {slots.beforeExplore}

      {/* The areas as the inventory behind "Do next", folded because the list
          above already says what to do. */}
      {slots.actions && (
        <AttentionSection
          summary={summary}
          base={base}
          inventory
          LinkComponent={LinkComponent}
          copy={c.attention}
        />
      )}

      <OverviewSection title={c.exploreTitle}>
        <ExploreCards
          cards={cards}
          more={moreDoors}
          moreLabel={c.exploreMore}
          LinkComponent={LinkComponent}
        />
      </OverviewSection>
    </PageFrame>
  );
}
