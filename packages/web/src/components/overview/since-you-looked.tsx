"use client";

/**
 * "Since you looked": what changed in the repository since this browser last
 * showed it, on the Overview.
 *
 * A returning reader (one with a stored marker, see `since-marker.ts`) gets
 * this in place of the seven-day health line; a first visit keeps that line
 * and opens the panel on the last seven days. The window picker and the
 * Plain/Technical toggle are the only controls; Technical needs the model, so
 * without one it is disabled with the reason.
 *
 * The body is the shared `ChangeBriefing` card from `@repowise-dev/ui`: the
 * repository model's prose once it is written (its sections open in a side
 * sheet, `?briefing=`), else the briefing built from the index. This file owns
 * the visit marker, the controls, the notes and the links.
 * A repository with no changes indexed (404) or a failed request shows the
 * seven-day line alone.
 */

import { useEffect, useMemo, useState, type ReactNode } from "react";
import Link from "next/link";
import { useQueryState } from "nuqs";
import { useTranslations } from "next-intl";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import {
  breaksSummary,
  ChangeBriefing,
  ChangeBriefingSkeleton,
  changesPending,
  isOutsideComponents,
  OverviewSection,
  type Briefing,
  type BriefingLinks,
  type WeekChange,
} from "@repowise-dev/ui/overview";
import { formatScore } from "@repowise-dev/types/health";
import { formatDate } from "@repowise-dev/ui/lib/format";
import type { BriefingDepth, BriefingWindowKind } from "@/lib/api/changes";
import { briefingPending, useChangeBriefing } from "@/lib/hooks/use-change-briefing";
import { pageHref } from "@/lib/utils/page-href";
import { useCanAsk } from "@/components/setup/use-setup";
import { apiAnchor, changeHref, commitsViewHref } from "@/lib/changes";
import { useKeepSeen, useSinceWindow } from "@/lib/hooks/use-since-window";
import { markerDate } from "@/lib/since-marker";
import { ACTION_LINK } from "@repowise-dev/ui/shared/link-styles";

type T = ReturnType<typeof useTranslations<"overview.since">>;

/** The knowledge graph in "since" mode for the same window, with `component` selected when named. */
export function graphHref(repoId: string, kind: BriefingWindowKind, component?: string): string {
  const q = new URLSearchParams({ since: "true", window: kind });
  if (component) q.set("component", component);
  return `/repos/${repoId}/knowledge-graph?${q.toString()}`;
}

/** The wiki page for a component's root, or null when it has none to open (the repository root). */
function docsHref(repoId: string, root: string | null | undefined): string | null {
  return !root || root === "." ? null : pageHref(repoId, `module_page:${root}`);
}

/** Where the shared card's links lead in this app. */
export function briefingLinks(repoId: string, kind: BriefingWindowKind): BriefingLinks {
  return {
    change: (id, symbolId) => ({
      href: changeHref(repoId, id) + (symbolId ? `#${encodeURIComponent(apiAnchor(symbolId))}` : ""),
    }),
    file: (path) => pageHref(repoId, `file_page:${path}`),
    docs: (root) => docsHref(repoId, root),
    allChanges: commitsViewHref(repoId, "changes"),
    component: (component) => graphHref(repoId, kind, component),
    map: graphHref(repoId, kind),
  };
}

export function SinceYouLooked({
  repoId,
  weekLine,
  week,
}: {
  repoId: string;
  /** The seven-day line, shown only when there is no briefing to show. */
  weekLine: ReactNode;
  /** Its figures: the health score folds into the briefing's numbers line, so the page has one "what changed" block. */
  week?: WeekChange | undefined;
}) {
  const { marker, kind, setKind } = useSinceWindow(repoId);
  const [depth, setDepth] = useState<BriefingDepth>("plain");
  // The open full-briefing section belongs to the window and depth it was read in.
  const [, setBriefingParam] = useQueryState("briefing");
  const canAsk = useCanAsk(repoId);

  const { briefing, error, notFound, stalled } = useChangeBriefing(
    marker === undefined ? null : repoId,
    kind,
    depth,
    marker ?? null,
  );
  useKeepSeen(repoId, marker, briefing?.window);

  // Once any briefing has shown this visit, a failed request keeps the panel
  // and its controls (a failed poll keeps its briefing; a failed switch says so).
  // Kept per repository, so moving to another one starts from its own first visit.
  const [shownFor, setShownFor] = useState<string | null>(null);
  useEffect(() => {
    if (briefing) setShownFor(repoId);
  }, [briefing, repoId]);

  // No changes indexed always reads as the seven-day line alone.
  if (marker === undefined || notFound || (error && !briefing && shownFor !== repoId)) return <>{weekLine}</>;
  return (
    <>
      <BriefingPanel
        repoId={repoId}
        briefing={briefing}
        kind={kind}
        depth={depth}
        marker={marker}
        failed={!!error && !briefing}
        week={week}
        canAsk={canAsk}
        stalled={stalled}
        onKind={(k) => {
          setKind(k);
          void setBriefingParam(null);
        }}
        onDepth={(d) => {
          setDepth(d);
          void setBriefingParam(null);
        }}
      />
    </>
  );
}

export function BriefingPanel({
  repoId,
  briefing,
  kind,
  depth,
  marker,
  failed = false,
  stalled = false,
  week,
  canAsk = true,
  onKind,
  onDepth,
}: {
  repoId: string;
  briefing: Briefing | undefined;
  kind: BriefingWindowKind;
  depth: BriefingDepth;
  marker: string | null;
  /** This window's request failed; another window's briefing has shown. */
  failed?: boolean;
  /** Polling ran out while the server still reported work in progress. */
  stalled?: boolean;
  week?: WeekChange | undefined;
  canAsk?: boolean;
  onKind: (kind: BriefingWindowKind) => void;
  onDepth: (depth: BriefingDepth) => void;
}) {
  const t = useTranslations("overview.since");
  const current = briefing && briefing.window.kind === kind ? briefing : undefined;
  // While another window or depth loads, the last briefing stays on screen,
  // dimmed, so the section keeps its height instead of collapsing to one line
  // and springing back.
  const [last, setLast] = useState<Briefing | undefined>(undefined);
  if (current && current !== last) setLast(current);
  const shown = current ?? (failed ? undefined : last);
  const stale = !current && !!shown;
  const modelOff = current?.prose_status === "off";
  // Technical picked before the answer said there is no model reads as Plain.
  const shownDepth = modelOff ? "plain" : depth;
  // Structure still being read or the summary still being written: say the section is refreshing.
  const refreshing = !!current && briefingPending(current) && !stalled;
  const controls = (
    <div className="flex flex-wrap items-center gap-3">
      {refreshing && (
        <span role="status" className="inline-flex items-center gap-1.5 text-xs text-[var(--color-text-secondary)]">
          <span aria-hidden className="size-1.5 animate-pulse rounded-full bg-[var(--color-text-tertiary)] motion-reduce:animate-none" />
          {t("refreshing")}
        </span>
      )}
      <BriefingControls kind={kind} depth={shownDepth} marker={marker} modelOff={modelOff} onKind={onKind} onDepth={onDepth} />
    </div>
  );
  return (
    <OverviewSection
      title={t("title")}
      description={
        current
          ? [healthText(week, current, t), windowSummary(current, marker, t)].filter(Boolean).join(" · ")
          : stale
            ? t("loading")
            : undefined
      }
      action={controls}
    >
      {/* Announced to assistive technology while a window or depth loads. */}
      <span role="status" className="sr-only">
        {stale ? t("loading") : ""}
      </span>
      {shown ? (
        <div aria-busy={stale || undefined} inert={stale || undefined} className={stale ? "opacity-50" : undefined}>
          <BriefingBody repoId={repoId} briefing={shown} marker={marker} depth={shownDepth} stalled={stalled && !stale} canAsk={canAsk} />
        </div>
      ) : (
        <>
          <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{t(failed ? "failed" : "loading")}</p>
          {!failed && <ChangeBriefingSkeleton />}
        </>
      )}
      {current && week?.health && week.scoringChanged && (
        <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{t("healthScoringChanged")}</p>
      )}
    </OverviewSection>
  );
}

/** The window in numbers first: changes, components, possible breaks, then the dates. */
export function windowSummary(b: Briefing, marker: string | null, t: T): string {
  const w = b.window;
  if (w.changes === 0) return "";
  const range =
    w.kind === "since"
      ? t("rangeSince", { date: formatDate(markerDate(marker) ?? w.since) })
      : t("rangeDays", { days: w.kind === "30d" ? 30 : 7, date: formatDate(w.until) });
  return t("summary", {
    changes: w.changes,
    components: w.components_touched,
    breaks: breaksSummary(b, t),
    range,
  });
}

/** The window picker and the depth toggle; Since last visit and Technical say why when they cannot act. */
function BriefingControls({
  kind,
  depth,
  marker,
  modelOff,
  onKind,
  onDepth,
}: {
  kind: BriefingWindowKind;
  depth: BriefingDepth;
  marker: string | null;
  modelOff: boolean;
  onKind: (kind: BriefingWindowKind) => void;
  onDepth: (depth: BriefingDepth) => void;
}) {
  const t = useTranslations("overview.since");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <Segmented<BriefingWindowKind>
        label={t("windowLabel")}
        value={kind}
        onChange={onKind}
        options={[
          { value: "since", label: t("windowSince"), disabledReason: marker ? undefined : t("windowSinceFirst") },
          { value: "7d", label: t("window7d") },
          { value: "30d", label: t("window30d") },
        ]}
      />
      <Segmented<BriefingDepth>
        label={t("depthLabel")}
        value={depth}
        onChange={onDepth}
        options={[
          { value: "plain", label: t("depthPlain") },
          { value: "technical", label: t("depthTechnical"), disabledReason: modelOff ? t("depthNeedsModel") : undefined },
        ]}
      />
    </div>
  );
}

/**
 * The health score for the numbers line. Its move is the seven-day trend, so
 * it is told only beside the seven-day window, and never across a change of
 * scoring, when the score is shown alone and a note under the briefing says why.
 */
function healthText(week: WeekChange | undefined, b: Briefing, t: T): string {
  const h = week?.health;
  if (!week || !h) return "";
  const score = formatScore(h.now);
  if (week.scoringChanged) return t("healthScore", { score });
  // The move is the seven days to today; the briefing's seven days end at the
  // newest change. On a quiet repository those differ: the score alone then.
  const ends = b.window.until ? Math.abs(Date.parse(b.window.until) - week.until.getTime()) : Infinity;
  if (b.window.kind !== "7d" || !(ends <= DAY_MS)) return t("healthScore", { score });
  return h.delta == null ? t("healthSteady", { score }) : t("healthMove", { score, delta: signedDelta(h.delta) });
}

const DAY_MS = 86_400_000;

/** "+0.2" or "−0.1", with a true minus sign. */
function signedDelta(delta: number): string {
  return `${delta > 0 ? "+" : "−"}${Math.abs(delta).toFixed(1)}`;
}

function BriefingBody({
  repoId,
  briefing,
  marker,
  depth,
  stalled,
  canAsk,
}: {
  repoId: string;
  briefing: Briefing;
  marker: string | null;
  depth: BriefingDepth;
  stalled: boolean;
  canAsk: boolean;
}) {
  const t = useTranslations("overview.since");
  const [section, setSection] = useQueryState("briefing");
  const kind = briefing.window.kind as BriefingWindowKind;
  const links = useMemo(() => briefingLinks(repoId, kind), [repoId, kind]);
  const notes = statusNotes(briefing, t, stalled);
  const noteLine = notes.length > 0 && <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{notes.join(" ")}</p>;
  if (briefing.window.changes === 0) {
    return (
      <div className="flex flex-col gap-2">
        {noteLine}
        <p className="m-0 text-sm text-[var(--color-text-secondary)]">
          {kind === "since"
            ? t("nothingSince", { date: formatDate(markerDate(marker) ?? briefing.window.since) })
            : t("nothingInWindow")}
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      {noteLine}
      <ChangeBriefing
        briefing={briefing}
        text={t}
        links={links}
        LinkComponent={Link}
        sheet={{
          open: section || null,
          onOpen: (slug) => void setSection(slug),
          title: t("title"),
          summary: `${windowSummary(briefing, marker, t)} · ${t(depth === "technical" ? "depthTechnical" : "depthPlain")}`,
        }}
      />
      {canAsk && <AskThisWindow repoId={repoId} briefing={briefing} />}
    </div>
  );
}

function statusNotes(b: Briefing, t: T, stalled: boolean): string[] {
  const notes: string[] = [];
  // History rewritten (a force-push) since the visit: the window is what is stored now.
  const w = b.window as Briefing["window"] & { history_reset?: boolean; history_rebuilt?: boolean; history_from?: string | null };
  // A rebuilt store lost the reader's place: the window is by merge date, so say so.
  if (w.history_rebuilt) notes.push(t("historyRebuilt", { date: formatDate(w.since) }));
  else if (w.history_reset) notes.push(t("historyReset"));
  // Indexed history starts inside the window: say what it really covers.
  if (w.history_from) notes.push(t("historyFrom", { date: formatDate(w.history_from) }));
  const reading = changesPending(b);
  if (reading > 0) notes.push(t("structurePending", { count: reading }));
  if ((b.coverage.structure_failed ?? 0) > 0) notes.push(t("structureFailed", { count: b.coverage.structure_failed ?? 0 }));
  if (b.prose_status === "writing" && !stalled) notes.push(t("proseWriting"));
  if (b.prose_status === "failed") notes.push(t("proseFailed"));
  // Polling gave up while the server still said it was working: say so, never spin forever.
  if (stalled) notes.push(t("stalled"));
  return notes;
}

/**
 * Two questions about this window, each opening chat. Only for the seven-day
 * window: the chat agent reads the same seven-day briefing through
 * `get_overview(include=["changes"])`, so it can answer from the same facts.
 * Ceiling: 30 days and "since last visit" need that call to take a window
 * before they can be offered honestly.
 */
function AskThisWindow({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  if (briefing.window.kind !== "7d") return null;
  const top = briefing.themes.find((theme) => !isOutsideComponents(theme));
  const questions = [
    top ? t("askComponent", { name: top.title || top.component }) : null,
    t("askBreaks"),
  ].filter((q): q is string => q !== null);
  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
      <span className="text-[var(--color-text-tertiary)]">{t("askLabel")}</span>
      {questions.map((q) => (
        <Link
          key={q}
          href={`/repos/${repoId}/chat?q=${encodeURIComponent(q)}`}
          className={ACTION_LINK}
        >
          {q}
        </Link>
      ))}
    </p>
  );
}
