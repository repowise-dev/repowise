import * as React from "react";
import type { OverviewSummaryResponse } from "@repowise-dev/types/overview";
import { formatNumber } from "../lib/format";
import { fileEntityPath } from "../shared/entity";
import { PageFrame } from "../shared/page-shell";
import { AttentionSection, type AttentionSectionCopy } from "./attention-section";
import type { CommitRow } from "./activity-lists";
import { ChangeLine, type ChangeLineCopy } from "./change-line";
import { ExploreCards } from "./explore-cards";
import { HealthLede, type HealthLedeCopy } from "./health-lede";
import { HotspotTable } from "./hotspot-table";
import {
  buildChangeStats,
  buildExplore,
  buildExploreCards,
  buildReads,
  previousSnapshotAt,
  resolveOverviewRoutes,
  type OverviewModelCopy,
  type OverviewRoutes,
} from "./overview-model";
import { ReadsColumn } from "./reads-column";
import { OverviewSection, SectionLink } from "./section";
import { ScoreProof, type VerdictCopy } from "./verdict-band";

/** Hotspot rows shown before deferring to Code Health. */
const HOTSPOT_ROWS = 5;

export interface OverviewBodySlots {
  /** The identity header. Each host builds its own: OSS carries reindex
   *  actions, hosted carries a snapshot chip, and neither is expressible as a
   *  prop of the other. */
  header?: React.ReactNode;
  /** Under the reads column. Hosted puts its MCP connect card here. */
  afterReads?: React.ReactNode;
  /** Standing conditions beside the health figure, between the score's proof
   *  and the documentation read (OSS: the ownership posture from the report). */
  posture?: React.ReactNode;
  /** What to do first: the report's top items, right under the verdict. */
  startHere?: React.ReactNode;
  /** The one next setup step (connect an agent, write docs with a model),
   *  under the work lists. */
  nextStep?: React.ReactNode;
  /** A section after Do next and recent wins. Hosted's index-coverage
   *  panel, OSS's publish panel. */
  beforeExplore?: React.ReactNode;
  /** The ask box, full width under the health lede. Omitted where the host
   *  routes to a chat page from Explore instead. */
  ask?: React.ReactNode;
  /** The "Do next" list, bound to the host's routes and write path, folded
   *  under Start here as the full list. When present the per-detector areas
   *  fold into an inventory lower down; when absent (a host not yet serving
   *  actions) the areas take its place. */
  actions?: React.ReactNode;
  /** What got better recently, directly under "Do next". Omitted, nothing
   *  renders in its place. */
  wins?: React.ReactNode;
}

export interface OverviewBodyProps {
  summary: OverviewSummaryResponse;
  routes: OverviewRoutes;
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
  healthLede?: Partial<HealthLedeCopy> | undefined;
  changeLine?: Partial<ChangeLineCopy> | undefined;
  /** Rows the model builds: reads, explore cards and further doors. */
  model?: Partial<OverviewModelCopy> | undefined;
  attention?: Partial<AttentionSectionCopy> | undefined;
  verdict?: Partial<VerdictCopy> | undefined;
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
 * In reading order: the verdict (health, the score's proof, standing
 * conditions, documentation, what moved), what to do first and the full list
 * behind it, the next setup step, doors into the pages that own each subject,
 * the ask box, and the inventory folded at the bottom. Anything a deeper page
 * already shows in full is a link from Explore rather than a copy here.
 */
export function OverviewBody({
  summary,
  routes,
  LinkComponent,
  slots = {},
  copy,
}: OverviewBodyProps) {
  const c = { ...OVERVIEW_BODY_COPY, ...copy };
  const resolved = resolveOverviewRoutes(routes);
  const { base } = resolved;
  const { stats, health } = summary;

  const reads = buildReads(summary, routes, c.model);
  const cards = buildExploreCards(summary, routes, c.model);
  const carded = new Set(cards.map((card) => card.key));
  const moreDoors = buildExplore(summary, routes, c.model).filter((e) => !carded.has(e.key));
  const changeStats = buildChangeStats(summary, c.model);

  // The proof sits in the verdict at its own weight; the reads column keeps documentation.
  const docsReads = reads.filter((r) => r.key !== "accuracy");

  return (
    <PageFrame>
      {slots.header}

      <section
        aria-label={c.healthLede?.label ?? "Code health"}
        className="grid grid-cols-1 items-start gap-8 border-y border-[var(--color-border-default)] py-7 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)] lg:gap-14"
      >
        <div className="flex flex-col gap-4">
          <HealthLede
            score={health.average_health}
            hotspotHealth={health.hotspot_health}
            hotspotCount={stats.hotspot_count}
            fileCount={stats.file_count}
            href={`${base}/code-health`}
            LinkComponent={LinkComponent}
            copy={c.healthLede}
          />
          <ChangeLine since={previousSnapshotAt(summary)} stats={changeStats} copy={c.changeLine} bare />
        </div>
        <div className="flex flex-col gap-5">
          <ScoreProof
            accuracy={health.defect_accuracy}
            href={`${base}/code-health`}
            LinkComponent={LinkComponent}
            copy={c.verdict}
          />
          {slots.posture}
          <ReadsColumn items={docsReads} LinkComponent={LinkComponent} />
          {slots.afterReads}
        </div>
      </section>

      {slots.startHere}

      {slots.actions ?? (
        <AttentionSection
          summary={summary}
          base={base}
          LinkComponent={LinkComponent}
          copy={c.attention}
        />
      )}

      {slots.wins}

      {slots.nextStep}

      <OverviewSection title={c.exploreTitle}>
        <ExploreCards
          cards={cards}
          more={moreDoors}
          moreLabel={c.exploreMore}
          LinkComponent={LinkComponent}
        />
      </OverviewSection>

      {slots.ask}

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

      {/* The areas as the inventory behind "Do next", folded at the bottom
          because the lists above already say what to do. */}
      {slots.actions && (
        <AttentionSection
          summary={summary}
          base={base}
          inventory
          LinkComponent={LinkComponent}
          copy={c.attention}
        />
      )}
    </PageFrame>
  );
}
