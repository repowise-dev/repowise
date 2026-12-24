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
 * The body is the repository model's prose once it is written, else the
 * briefing built from the index: the top components with their changes, what
 * might break, the measured shape and how many other changes there were. With
 * prose the panel shows the short version and one row per later section; the
 * full briefing opens in a side sheet (`?briefing=`). What might break is
 * always rendered from the measured rows, with how many changes were checked.
 * A repository with no changes indexed (404) or a failed request shows the
 * seven-day line alone.
 */

import { createContext, useContext, useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode, type RefObject } from "react";
import Link from "next/link";
import { useQueryState } from "nuqs";
import { useTranslations } from "next-intl";
import { Markdown, type MarkdownLinkRenderer } from "@repowise-dev/ui/shared/markdown";
import { Sheet, SheetContent, SheetHeader, SheetTitle } from "@repowise-dev/ui/ui/sheet";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { OverviewSection, type WeekChange } from "@repowise-dev/ui/overview";
import { formatScore } from "@repowise-dev/types/health";
import { formatDate, formatNumber } from "@repowise-dev/ui/lib/format";
import type {
  BriefingDepth,
  BriefingWindowKind,
  ChangeBriefingResponse,
} from "@/lib/api/changes";
import { briefingPending, useChangeBriefing } from "@/lib/hooks/use-change-briefing";
import { pageHref } from "@/lib/utils/page-href";
import { useCanAsk } from "@/components/setup/use-setup";
import { apiAnchor, commitsViewHref } from "@/lib/changes";
import { defaultWindow, keepSeenMarker, markerDate, readVisitMarker, windowCoversVisit } from "@/lib/since-marker";

type Briefing = ChangeBriefingResponse;
type T = ReturnType<typeof useTranslations<"overview.since">>;

/** The signal counts a theme lists, in the order the server weighs them. */
const SIGNALS = ["lines", "changes", "visible", "files_added", "links", "dependencies", "breaking"] as const;
/** Rows the server lists before it caps (`FACT_ROWS`); a list this long may hold more. */
const FACT_ROWS = 20;

export function changeHref(repoId: string, changeId: string): string {
  return `/repos/${repoId}/changes/${encodeURIComponent(changeId)}`;
}

/** The knowledge graph in "since" mode for the same window, with `component` selected when named. */
export function graphHref(repoId: string, kind: BriefingWindowKind, component?: string): string {
  const q = new URLSearchParams({ since: "true", window: kind });
  if (component) q.set("component", component);
  return `/repos/${repoId}/knowledge-graph?${q.toString()}`;
}

/** A change id as a reader scans it: a full commit sha cut to seven characters. */
export function shortChangeId(id: string): string {
  return id.replace(/\b([0-9a-f]{7})[0-9a-f]{33}\b/g, "$1");
}

/** The prose with each cited change id (`[pr-12]`) linked to its change page. */
export function linkCitations(prose: string, repoId: string): string {
  return prose.replace(
    /\[([A-Za-z]+-[0-9A-Za-z._-]+)\](?!\()/g,
    (_m, id: string) => `[${shortChangeId(id)}](${changeHref(repoId, id)})`,
  );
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
  // undefined until read: storage exists only in the browser.
  const [marker, setMarker] = useState<string | null | undefined>(undefined);
  const [kind, setKind] = useState<BriefingWindowKind>("7d");
  const [depth, setDepth] = useState<BriefingDepth>("plain");
  // The open full-briefing section belongs to the window and depth it was read in.
  const [, setBriefingParam] = useQueryState("briefing");
  const canAsk = useCanAsk(repoId);
  useEffect(() => {
    const stored = readVisitMarker(repoId);
    setMarker(stored);
    setKind(defaultWindow(stored));
  }, [repoId]);

  const { briefing, error, notFound, stalled } = useChangeBriefing(
    marker === undefined ? null : repoId,
    kind,
    depth,
    marker ?? null,
  );
  // Only once a briefing has rendered, and only one that reaches back to the
  // visit's marker, does the reader count as having seen it.
  useEffect(() => {
    if (briefing && marker !== undefined && windowCoversVisit(marker, briefing.window)) {
      keepSeenMarker(repoId, briefing.window);
    }
  }, [repoId, briefing, marker]);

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
          <span aria-hidden className="size-1.5 animate-pulse rounded-full bg-[var(--color-accent-primary)]" />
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
          <CanAsk.Provider value={canAsk}>
            <BriefingBody repoId={repoId} briefing={shown} marker={marker} depth={shownDepth} stalled={stalled && !stale} />
          </CanAsk.Provider>
        </div>
      ) : (
        <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{t(failed ? "failed" : "loading")}</p>
      )}
    </OverviewSection>
  );
}

/** The facts a response carries beyond the generated types (additive, see the briefing contract). */
type BreakRow = {
  change_id?: string;
  symbol?: string;
  symbol_id?: string | null;
  qualified?: string | null;
  path?: string;
  change?: string;
  reason?: string | null;
  ref?: string | null;
  certainty?: "measured" | "uncertain" | null;
};
type Facts = {
  refs?: Record<string, string>;
  might_break_measured?: number;
};
type Coverage = Briefing["coverage"] & {
  api_checked?: number;
  api_eligible?: number;
  /** Checked changes with a file parsed on one side only, so compared in part. */
  api_partial?: number;
  /** Breaks left out, as a commit that landed no change of the window made them. */
  api_outside?: number;
  complete?: boolean;
};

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
    breaks: breaksText(b, t),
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
 * scoring, when the score is shown alone.
 */
function healthText(week: WeekChange | undefined, b: Briefing, t: T): string {
  const h = week?.health;
  if (!week || !h) return "";
  const score = formatScore(h.now);
  if (week.scoringChanged) return t("healthScoringChanged", { score });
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

/**
 * How many changes the interface comparison read, of the ones it could, or
 * null from a server that does not say (reading a change's structure is not
 * the same as comparing its interface, so it is not counted as checked).
 */
export function apiCoverage(
  b: Briefing,
): { checked: number; eligible: number; partial: number; complete: boolean } | null {
  const c = b.coverage as Coverage;
  if (c.api_checked === undefined || c.api_eligible === undefined) return null;
  const partial = c.api_partial ?? 0;
  return {
    checked: c.api_checked,
    eligible: c.api_eligible,
    partial,
    complete: c.complete ?? (c.api_checked >= c.api_eligible && partial === 0),
  };
}

/** "Checked N of M changes for interface breaks.", or empty when the server does not say. */
export function coverageLine(b: Briefing, t: T): string {
  const cov = apiCoverage(b);
  if (!cov) return "";
  const line = cov.partial > 0
    ? t("coverageCheckedPartial", { checked: cov.checked, eligible: cov.eligible, partial: cov.partial })
    : t("coverageChecked", { checked: cov.checked, eligible: cov.eligible });
  const outside = (b.coverage as Coverage).api_outside ?? 0;
  return outside > 0 ? `${line} ${t("coverageOutside", { count: outside })}` : line;
}

/** What an empty might-break list may honestly say: "nothing" only when every change was checked. */
export function noBreaksText(b: Briefing, t: T): string {
  const cov = apiCoverage(b);
  if (!cov) return t("noneFound");
  // Nothing compared yet is not "none found": say it is not checked, and why.
  if (cov.checked === 0 && !cov.complete) return b.coverage.structure_pending > 0 ? t("notCheckedYet") : t("notChecked");
  return cov.complete ? t("mightBreakNone") : t("noneFoundChecked", { checked: cov.checked });
}

/** The summary's break count: never "none" unless every change was checked. */
function breaksText(b: Briefing, t: T): string {
  const total = b.might_break_total ?? b.might_break.length;
  if (total > 0) return t("summaryBreaks", { count: total });
  const cov = apiCoverage(b);
  if (cov && cov.checked === 0 && !cov.complete) {
    return b.coverage.structure_pending > 0 ? t("summaryNotCheckedYet") : t("summaryNotChecked");
  }
  return cov?.complete ? t("summaryNoBreaks") : t("summaryNoneFound");
}

/** A cited change as the reader's forge writes it: the server's stored ref, or null (then not shown). */
function refFor(b: Briefing, id: string): string | null {
  return (b as Briefing & Facts).refs?.[id] ?? null;
}

const REF_CLASS =
  "font-mono text-[0.78em] text-[var(--color-text-tertiary)] no-underline transition-colors hover:text-[var(--color-accent-primary)] hover:underline focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/**
 * One change reference: quiet grey mono, orange only on hover. An id the
 * server gave no ref for is left out: the server maps every change it can
 * stand behind, so a guess at the forge's syntax would read as verified.
 */
function ChangeRef({ repoId, id, label }: { repoId: string; id: string; label: string | null }) {
  if (!label) return null;
  return (
    <Link href={changeHref(repoId, id)} title={id} className={REF_CLASS}>
      {label}
    </Link>
  );
}

/**
 * Links in the model's prose. A cited change becomes its quiet forge ref, to
 * the change's page in this app. Every other link renders as its text only:
 * the prose is generated from repository text, so a link in it is not ours.
 */
function useBriefingLinks(repoId: string, b: Briefing): MarkdownLinkRenderer {
  return useMemo<MarkdownLinkRenderer>(
    () =>
      function briefingLink(href, children) {
      const prefix = `/repos/${repoId}/changes/`;
      const rest = href.startsWith(prefix) ? href.slice(prefix.length) : "";
      if (rest && !/[/?#]/.test(rest)) {
        let id = rest;
        try {
          id = decodeURIComponent(id);
        } catch {
          /* a malformed escape in model-written text: keep the id as written */
        }
        const label = refFor(b, id);
        if (label) return <ChangeRef repoId={repoId} id={id} label={label} />;
        // No ref: a bare citation (its text is the id) is left out, never shown as
        // `pr-12`; words the model linked stay as words.
        return typeof children === "string" && CITATION_TEXT.test(children) ? null : <>{children}</>;
      }
      // Anything else the model wrote (another page, a chat question, a site) is its words only.
      return <>{children}</>;
    },
    [repoId, b],
  );
}

type SectionKind = "short" | "different" | "shape" | "break" | "keep" | "other";

export interface BriefingSection {
  /** The heading as written, or null for text before the first heading. */
  title: string | null;
  /** Which of the prompt's fixed sections this is; set once, so a translated title keeps its role. */
  kind: SectionKind;
  /** URL value for `?briefing=`: the heading in kebab case. */
  slug: string;
  body: string;
}

function slugOf(title: string): string {
  return title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "section";
}

/** The prose cut at its `## ` headings, in order. Prose with no headings is one untitled section. */
export function briefingSections(prose: string): BriefingSection[] {
  const sections: BriefingSection[] = [];
  const used = new Set<string>();
  let title: string | null = null;
  let lines: string[] = [];
  let fenced = false;
  const flush = () => {
    const body = lines.join("\n").trim();
    if (title === null && !body) return;
    // Two headings that read alike still get their own anchor.
    const base = title ? slugOf(title) : "top";
    let slug = base;
    for (let n = 2; used.has(slug); n++) slug = `${base}-${n}`;
    used.add(slug);
    sections.push({ title, slug, body, kind: sectionKind(title) });
  };
  for (const line of prose.split("\n")) {
    if (/^\s*(```|~~~)/.test(line)) fenced = !fenced;
    const m = fenced ? null : /^##\s+(.+?)\s*$/.exec(line);
    if (m) {
      flush();
      title = m[1] ?? "";
      lines = [];
    } else lines.push(line);
  }
  flush();
  return sections;
}

/** Which of the prompt's fixed sections this is, by its heading. */
function sectionKind(title: string | null): SectionKind {
  const h = (title ?? "").toLowerCase();
  if (h.startsWith("the short version")) return "short";
  if (h.startsWith("what is different")) return "different";
  if (h.startsWith("shape of the code")) return "shape";
  if (h.startsWith("might break")) return "break";
  if (h.startsWith("keep in mind")) return "keep";
  return "other";
}

const CITATION_TEXT = /^[A-Za-z]+-[0-9A-Za-z._-]+$/;

/** Plain text of markdown, citations and links removed, for a one-line gist. */
function plainText(md: string): string {
  return md
    .replace(/\[([^\]]*)\]\([^)]*\)/g, (_m, text: string) => (CITATION_TEXT.test(text) ? "" : text))
    .replace(/\[[A-Za-z]+-[0-9A-Za-z._-]+\]/g, "")
    .replace(/[*_`#>]/g, "")
    .replace(/\s+([.,;:])/g, "$1")
    .replace(/\s+/g, " ")
    .trim();
}

function bulletsOf(body: string): string[] {
  return body
    .split("\n")
    .filter((l) => /^\s*[-*]\s+/.test(l))
    .map((l) => plainText(l.replace(/^\s*[-*]\s+/, "")));
}

function firstSentence(body: string): string {
  const text = plainText(body.split("\n").filter((l) => l.trim() && !l.startsWith("#")).join(" "));
  const m = /^(.+?[.!?])(\s|$)/.exec(text);
  return m?.[1] ?? text;
}

/** One index row: a count and a one-line gist. The might-break and shape rows read the facts, never the prose. */
function sectionRow(section: BriefingSection, b: Briefing, t: T): { count: string; gist: string } {
  const kind = section.kind;
  if (kind === "break") return breakRow(b, t);
  if (kind === "shape") return { count: "", gist: shapeText(b, t) };
  if (kind === "different") {
    const subs = section.body
      .split("\n")
      .filter((l) => /^###\s+/.test(l))
      .map((l) => plainText(l.replace(/^###\s+/, "")));
    if (subs.length) return { count: t("sectionThemes", { count: subs.length }), gist: subs.join(" · ") };
  }
  const bullets = bulletsOf(section.body);
  if (bullets.length > 1) {
    return {
      count: t("sectionItems", { count: bullets.length }),
      gist: `${bullets[0]} ${t("gistMore", { count: bullets.length - 1 })}`,
    };
  }
  return { count: "", gist: bullets[0] ?? firstSentence(section.body) };
}

function breakRow(b: Briefing, t: T): { count: string; gist: string } {
  const total = b.might_break_total ?? b.might_break.length;
  const measured = (b as Briefing & Facts).might_break_measured;
  if (total === 0) return { count: "0", gist: `${noBreaksText(b, t)} ${coverageLine(b, t)}`.trim() };
  // Older servers do not say which rows are confirmed: count them without the word "measured".
  const counts =
    measured === undefined
      ? t("breakCount", { count: total })
      : measured < total
        ? t("breakSplit", { measured, uncertain: total - measured })
        : t("breakMeasured", { count: total });
  return { count: String(total), gist: `${counts} ${coverageLine(b, t)}`.trim() };
}

function BriefingBody({
  repoId,
  briefing,
  marker,
  depth,
  stalled,
}: {
  repoId: string;
  briefing: Briefing;
  marker: string | null;
  depth: BriefingDepth;
  stalled: boolean;
}) {
  const t = useTranslations("overview.since");
  const notes = statusNotes(briefing, t, stalled);
  const noteLine = notes.length > 0 && <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{notes.join(" ")}</p>;
  if (briefing.window.changes === 0) {
    return (
      <div className="flex flex-col gap-2">
        {noteLine}
        <p className="m-0 text-sm text-[var(--color-text-secondary)]">
          {briefing.window.kind === "since"
            ? t("nothingSince", { date: formatDate(markerDate(marker) ?? briefing.window.since) })
            : t("nothingInWindow")}
        </p>
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-4">
      {noteLine}
      {briefing.prose_status === "ready" && briefing.prose ? (
        <Written repoId={repoId} briefing={briefing} prose={briefing.prose} marker={marker} depth={depth} />
      ) : (
        <Measured repoId={repoId} briefing={briefing} />
      )}
    </div>
  );
}

/** Changes whose structure is still to read: the pending compare of the window's two ends is none. */
function changesPending(b: Briefing): number {
  return b.coverage.structure_pending - (b.coverage.api_pending ? 1 : 0);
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

/** `?briefing=` value that opens the sheet at its top. */
const TOP = "full";

/**
 * The model's briefing on the Overview: the short version open, then one
 * quiet row per later section with its count and gist. Every row opens the
 * full briefing in the side sheet at that section; the open section is the
 * `briefing` query value, so a link (or an agent) can open it directly.
 */
function Written({
  repoId,
  briefing,
  prose,
  marker,
  depth,
}: {
  repoId: string;
  briefing: Briefing;
  prose: string;
  marker: string | null;
  depth: BriefingDepth;
}) {
  const t = useTranslations("overview.since");
  const [param, setOpen] = useQueryState("briefing");
  const open = param || null;
  // The control that opened the sheet, so closing it puts focus back there.
  const opener = useRef<HTMLElement | null>(null);
  // Where focus goes on close when the sheet was opened by a link, not a control here.
  const readMore = useRef<HTMLButtonElement | null>(null);
  const openAt = (slug: string) => (e: MouseEvent<HTMLElement>) => {
    opener.current = e.currentTarget;
    void setOpen(slug);
  };
  const renderLink = useBriefingLinks(repoId, briefing);
  const breakTitle = t("mightBreakTitle");
  const sections = useMemo(
    () => withBreakSection(briefingSections(linkCitations(prose, repoId)), breakTitle),
    [prose, repoId, breakTitle],
  );
  const [lead, ...rest] = sections;
  return (
    <div className="flex flex-col gap-3">
      {lead && (
        <div className="flex flex-col gap-1.5">
          <p className={MICRO}>{lead.title ?? t("shortVersion")}</p>
          <div className="max-w-[72ch] [&_li]:text-[var(--color-text-secondary)] [&_p]:text-[var(--color-text-secondary)]">
            <Markdown content={lead.body} density="narrow" fill renderLink={renderLink} untrusted />
          </div>
        </div>
      )}
      {rest.length > 0 && (
        <ul className="m-0 flex max-w-[72ch] list-none flex-col p-0">
          {rest.map((section) => {
            const row = sectionRow(section, briefing, t);
            return (
              <li key={section.slug} className="border-t border-[var(--color-border-default)]">
                <button
                  type="button"
                  onClick={openAt(section.slug)}
                  aria-haspopup="dialog"
                  className="group grid w-full grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5 py-2.5 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
                >
                  <span className="text-sm font-medium text-[var(--color-text-primary)] group-hover:text-[var(--color-accent-primary)]">
                    {section.title}
                  </span>
                  <span className="text-right font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">{row.count}</span>
                  <span className="col-span-2 line-clamp-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">{row.gist}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <button
        ref={readMore}
        type="button"
        onClick={openAt(TOP)}
        aria-haspopup="dialog"
        className="self-start text-xs font-medium text-[var(--color-accent-primary)] hover:underline focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
      >
        {t("readMore")} <span aria-hidden>→</span>
      </button>
      <AskThisWindow repoId={repoId} briefing={briefing} />
      <BriefingSheet
        open={open}
        onClose={() => void setOpen(null)}
        onSection={(slug) => void setOpen(slug)}
        opener={opener}
        fallbackFocus={readMore}
        repoId={repoId}
        briefing={briefing}
        sections={sections}
        marker={marker}
        depth={depth}
        renderLink={renderLink}
      />
    </div>
  );
}

/** The sections with a might-break section always present: the facts show even if the prose left it out. */
function withBreakSection(sections: BriefingSection[], title: string): BriefingSection[] {
  if (sections.some((s) => s.kind === "break")) return sections;
  const at = sections.findIndex((s) => s.kind === "keep");
  const added: BriefingSection = { title, slug: "might-break-for-you", body: "", kind: "break" };
  return at < 0 ? [...sections, added] : [...sections.slice(0, at), added, ...sections.slice(at)];
}

/**
 * The full briefing in the shared right side sheet. The Overview stays put
 * behind it, the sheet scrolls on its own at a reading width, and Esc or a
 * click outside closes it. `open` is the `briefing` query value: `full` for
 * the top, or a section's slug to start there.
 */
function BriefingSheet({
  open,
  onClose,
  onSection,
  repoId,
  briefing,
  sections,
  marker,
  depth,
  renderLink,
  opener,
  fallbackFocus,
}: {
  open: string | null;
  onClose: () => void;
  onSection: (slug: string) => void;
  opener: RefObject<HTMLElement | null>;
  fallbackFocus: RefObject<HTMLElement | null>;
  repoId: string;
  briefing: Briefing;
  sections: BriefingSection[];
  marker: string | null;
  depth: BriefingDepth;
  renderLink: MarkdownLinkRenderer;
}) {
  const t = useTranslations("overview.since");
  const body = useRef<HTMLDivElement>(null);
  const isOpen = open !== null;
  useEffect(() => {
    if (!isOpen) return;
    // The sheet mounts in a portal: wait a frame for it, then bring the section into view.
    const frame = requestAnimationFrame(() => {
      const el = open && open !== TOP ? document.getElementById(`briefing-${open}`) : null;
      if (el && body.current?.contains(el)) {
        el.scrollIntoView?.({ block: "start" });
        // Keyboard and screen reader land where the eye does.
        el.querySelector<HTMLElement>("h3")?.focus({ preventScroll: true });
      } else body.current?.scrollTo?.({ top: 0 });
    });
    return () => cancelAnimationFrame(frame);
  }, [isOpen, open]);
  return (
    <Sheet open={isOpen} onOpenChange={(next) => !next && onClose()}>
      <SheetContent
        side="right"
        closeLabel={t("closeBriefing")}
        aria-describedby={undefined}
        className="w-full max-w-full sm:w-[40rem]"
        onCloseAutoFocus={(e) => {
          // Opened from a row: back to that row. Opened from a link: the "read the full briefing" control.
          const target = opener.current?.isConnected ? opener.current : fallbackFocus.current;
          if (target?.isConnected) {
            e.preventDefault();
            target.focus();
          }
        }}
      >
        <SheetHeader className="gap-2 border-b border-[var(--color-border-default)] px-6 pb-3 pr-14 pt-5">
          <SheetTitle className="text-lg">{t("title")}</SheetTitle>
          <p className="m-0 text-xs leading-relaxed text-[var(--color-text-tertiary)]">
            {windowSummary(briefing, marker, t)} · {t(depth === "technical" ? "depthTechnical" : "depthPlain")}
          </p>
          <nav aria-label={t("sectionsNav")} className="flex flex-wrap gap-x-4 gap-y-1">
            {sections.map((s) => (
              <button
                key={s.slug}
                type="button"
                onClick={() => onSection(s.slug)}
                aria-current={open === s.slug ? "location" : undefined}
                className={`text-xs hover:text-[var(--color-text-primary)] focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${
                  open === s.slug ? "font-semibold text-[var(--color-text-primary)]" : "text-[var(--color-text-secondary)]"
                }`}
              >
                {s.title ?? t("shortVersion")}
              </button>
            ))}
          </nav>
        </SheetHeader>
        <div ref={body} className="flex-1 overflow-y-auto overscroll-contain px-6 pb-16 pt-5">
          <div className="flex max-w-[70ch] flex-col gap-8">
            {sections.map((s) => (
              <section key={s.slug} id={`briefing-${s.slug}`} className="flex scroll-mt-4 flex-col gap-2">
                <h3 tabIndex={-1} className="m-0 text-lg font-semibold text-[var(--color-text-primary)] focus:outline-none">{s.title ?? t("shortVersion")}</h3>
                <SheetSection repoId={repoId} briefing={briefing} section={s} depth={depth} renderLink={renderLink} />
              </section>
            ))}
            <p className="m-0 border-t border-[var(--color-border-default)] pt-4 text-[11px] text-[var(--color-text-tertiary)]">
              {t("writtenByModel")}
            </p>
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}

function SheetSection({
  repoId,
  briefing,
  section,
  depth,
  renderLink,
}: {
  repoId: string;
  briefing: Briefing;
  section: BriefingSection;
  depth: BriefingDepth;
  renderLink: MarkdownLinkRenderer;
}) {
  const t = useTranslations("overview.since");
  const kind = section.kind;
  const prose = section.body ? <Markdown content={section.body} density="reading" fill renderLink={renderLink} untrusted /> : null;
  if (kind === "shape") {
    return (
      <>
        <p className="m-0 font-mono text-[13px] tabular-nums text-[var(--color-text-secondary)]">{shapeText(briefing, t)}</p>
        {prose}
      </>
    );
  }
  if (kind === "break") {
    const rows = briefing.might_break;
    const total = briefing.might_break_total ?? rows.length;
    const list = <BreakList repoId={repoId} rows={rows} total={total} briefing={briefing} />;
    return (
      <>
        {prose}
        {/* The rows come from the measured facts, never only from the prose. Plain folds them under its sentence. */}
        {rows.length > 0 && prose && depth === "plain" ? (
          <details className="text-sm">
            <summary className="cursor-pointer text-[13px] text-[var(--color-text-secondary)]">{t("breakRows", { count: total })}</summary>
            <div className="mt-2">{list}</div>
          </details>
        ) : (
          list
        )}
        {/* The server appends the coverage line to the prose; say it here when there is none. */}
        {!prose && coverageLine(briefing, t) && <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{coverageLine(briefing, t)}</p>}
      </>
    );
  }
  if (kind === "different") {
    return (
      <>
        {prose}
        <WikiLine repoId={repoId} briefing={briefing} />
      </>
    );
  }
  return prose;
}

function componentName(theme: { component: string; title?: string | null }): string {
  return theme.title || theme.component;
}

/** The wiki page for a component's root, or null when it has none to open (the repository root). */
function moduleHref(repoId: string, root: string | null | undefined): string | null {
  if (!root || root === ".") return null;
  return pageHref(repoId, `module_page:${root}`);
}

/** The changed components, each a door to its wiki page, then the map in since mode. */
function WikiLine({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  const pages = briefing.themes.flatMap((theme) => {
    const href = moduleHref(repoId, theme.root);
    return href ? [{ theme, href }] : [];
  });
  return (
    <p className="m-0 mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-secondary)]">
      {pages.length > 0 && <span className="text-[var(--color-text-tertiary)]">{t("readInWiki")}</span>}
      {pages.map(({ theme, href }) => (
        <Link
          key={theme.component}
          href={href}
          className="underline decoration-[var(--color-border-default)] decoration-dotted underline-offset-4 hover:text-[var(--color-text-primary)] hover:decoration-current"
        >
          {componentName(theme)}
        </Link>
      ))}
      <Link
        href={graphHref(repoId, briefing.window.kind as BriefingWindowKind)}
        className="hover:text-[var(--color-text-primary)] hover:underline"
      >
        {t("onTheMap")} <span aria-hidden>→</span>
      </Link>
    </p>
  );
}

const MICRO = "m-0 font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** The briefing built from the index, without a model's words. */
function Measured({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  return (
    <div className="flex flex-col gap-4">
      {briefing.themes.length > 0 && (
        <ul className="m-0 flex list-none flex-col gap-3 p-0">
          {briefing.themes.map((theme) => {
            const wiki = moduleHref(repoId, theme.root);
            return (
              <li key={theme.component} className="flex flex-col gap-1">
                <p className="m-0 flex flex-wrap items-baseline gap-x-2 text-sm">
                  <Link
                    href={graphHref(repoId, briefing.window.kind as BriefingWindowKind, theme.component)}
                    title={t("onMap", { name: componentName(theme) })}
                    className="font-medium text-[var(--color-text-primary)] hover:text-[var(--color-accent-primary)] hover:underline"
                  >
                    {componentName(theme)}
                  </Link>
                  <span className="text-xs tabular-nums text-[var(--color-text-tertiary)]">{signalsText(theme.signals, t)}</span>
                  {wiki && (
                    <Link href={wiki} className="text-xs text-[var(--color-text-tertiary)] hover:text-[var(--color-text-primary)] hover:underline">
                      {t("wiki")}
                    </Link>
                  )}
                </p>
                <ThemeChanges repoId={repoId} theme={theme} />
              </li>
            );
          })}
        </ul>
      )}
      <div className="flex flex-col gap-1">
        <p className={MICRO}>{t("mightBreakTitle")}</p>
        <BreakList
          repoId={repoId}
          rows={briefing.might_break}
          total={briefing.might_break_total ?? briefing.might_break.length}
          briefing={briefing}
        />
        {coverageLine(briefing, t) && <p className="m-0 text-[11px] text-[var(--color-text-tertiary)]">{coverageLine(briefing, t)}</p>}
      </div>
      <div className="flex flex-col gap-1">
        <p className={MICRO}>{t("shapeTitle")}</p>
        <p className="m-0 text-xs tabular-nums text-[var(--color-text-secondary)]">{shapeText(briefing, t)}</p>
      </div>
      {briefing.other_changes > 0 && (
        <Link href={commitsViewHref(repoId, "changes")} className="self-start text-xs text-[var(--color-accent-primary)] hover:underline">
          {t("otherChanges", { count: briefing.other_changes })}
        </Link>
      )}
      <AskThisWindow repoId={repoId} briefing={briefing} />
    </div>
  );
}

/** Whether a model can answer: set by the panel, read by the questions about the window. */
const CanAsk = createContext(true);

/**
 * Two questions about this window, each opening chat. Only for the seven-day
 * window: the chat agent reads the same seven-day briefing through
 * `get_overview(include=["changes"])`, so it can answer from the same facts.
 * Ceiling: 30 days and "since last visit" need that call to take a window
 * before they can be offered honestly.
 */
function AskThisWindow({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  const canAsk = useContext(CanAsk);
  if (!canAsk || briefing.window.kind !== "7d" || briefing.window.changes === 0) return null;
  const top = briefing.themes[0];
  const questions = [
    top ? t("askComponent", { name: componentName(top) }) : null,
    t("askBreaks"),
  ].filter((q): q is string => q !== null);
  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs">
      <span className="text-[var(--color-text-tertiary)]">{t("askLabel")}</span>
      {questions.map((q) => (
        <Link
          key={q}
          href={`/repos/${repoId}/chat?q=${encodeURIComponent(q)}`}
          className="text-[var(--color-text-secondary)] underline decoration-[var(--color-border-default)] underline-offset-4 hover:text-[var(--color-text-primary)] hover:decoration-current"
        >
          {q}
        </Link>
      ))}
    </p>
  );
}

/** A conventional-commit prefix (`feat(report): `) is the author's filing, not the reader's news. */
export function displayTitle(title: string): string {
  return title.replace(CONVENTIONAL_PREFIX, "");
}

/** Only the conventional-commit types: "Python: drop 3.8" keeps its first word. */
const CONVENTIONAL_PREFIX = /^(feat|fix|chore|docs|refactor|perf|test|build|ci|style|revert)(\([^)]*\))?!?:\s+/i;

/** A theme's top changes, each to its change page: the headline when a model wrote one, else the title. */
export function ThemeChanges({ repoId, theme }: { repoId: string; theme: Briefing["themes"][number] }) {
  const t = useTranslations("overview.since");
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-xs text-[var(--color-text-secondary)]">
      {theme.changes.map((ch) => {
        const ref = (ch as typeof ch & { ref?: string | null }).ref;
        return (
          <li key={ch.id} className="min-w-0 truncate">
            <Link href={changeHref(repoId, ch.id)} className="hover:text-[var(--color-text-primary)] hover:underline">
              {ch.headline || displayTitle(ch.title)}
              {ref ? <span className="ml-1.5 font-mono text-[0.78em] text-[var(--color-text-tertiary)]">{ref}</span> : null}
            </Link>
          </li>
        );
      })}
      {(theme.more_changes ?? 0) > 0 && (
        <li className="text-[var(--color-text-tertiary)]">{t("moreChanges", { count: theme.more_changes ?? 0 })}</li>
      )}
    </ul>
  );
}

/**
 * A row's certainty: the server's, else the contract's rule for rows stored
 * before it was written (a removal or a breaking signature is measured; any
 * other signature change is not confirmed).
 */
function certaintyOf(row: BreakRow & { effect?: string | null }): "measured" | "uncertain" {
  if (row.certainty) return row.certainty;
  return row.change === "removed" || row.effect === "breaking" ? "measured" : "uncertain";
}

/** `Class.method` for a row: the server's `qualified`, else the local part of its `symbol_id`, else the bare name. */
export function qualifiedName(row: BreakRow): string {
  if (row.qualified) return row.qualified;
  const parts = row.symbol_id?.split("::") ?? [];
  return parts.length > 1 ? parts.slice(1).join(".") : (row.symbol ?? "");
}

/**
 * Public API the window removed or changed incompatibly, measured rows first
 * (the server's order), each with its file page and its change. An empty list
 * says "nothing" only when every change was checked; otherwise how many were.
 */
export function BreakList({
  repoId,
  rows: raw,
  total,
  briefing,
}: {
  repoId: string;
  rows: readonly Record<string, unknown>[];
  total: number;
  /** For the coverage-aware empty sentence and the forge refs. */
  briefing?: Briefing;
}) {
  const t = useTranslations("overview.since");
  const rows = (raw as readonly BreakRow[]).map((row) => ({ ...row, certainty: certaintyOf(row) }));
  if (rows.length === 0) {
    // A capped list can hold no rows while the total says there are some: never call that "nothing".
    if (total > 0) return <p className="m-0 text-xs text-[var(--color-text-secondary)]">{t("breakCount", { count: total })}</p>;
    return (
      <p className="m-0 text-xs text-[var(--color-text-secondary)]">{briefing ? noBreaksText(briefing, t) : t("mightBreakNone")}</p>
    );
  }
  return (
    <ul className="m-0 flex list-none flex-col gap-1 p-0 text-xs text-[var(--color-text-secondary)]">
      {rows.map((row, i) => (
        <BreakItem key={`${row.change_id}-${row.path}-${row.symbol}-${i}`} repoId={repoId} row={row} briefing={briefing} />
      ))}
      {total > rows.length && <li className="text-[var(--color-text-tertiary)]">{t("moreBreaking", { count: total - rows.length })}</li>}
    </ul>
  );
}

/** What happened to the interface: removed, changed incompatibly, or (not confirmed) its signature changed. */
function breakVerb(row: BreakRow): "mightBreakRemovedFrom" | "mightBreakSignatureIn" | "mightBreakChangedIn" {
  if (row.change === "removed") return "mightBreakRemovedFrom";
  return row.certainty === "uncertain" ? "mightBreakSignatureIn" : "mightBreakChangedIn";
}

/** One interface row: its name to the change page at that row, the file's page, and the change's ref. */
function BreakItem({ repoId, row, briefing }: { repoId: string; row: BreakRow; briefing: Briefing | undefined }) {
  const t = useTranslations("overview.since");
  const name = <span className="font-mono text-[var(--color-text-primary)]">{qualifiedName(row)}</span>;
  const anchor = row.symbol_id ? `#${encodeURIComponent(apiAnchor(row.symbol_id))}` : "";
  return (
    <li className="min-w-0 [overflow-wrap:anywhere]">
      {row.change_id ? (
        <Link href={`${changeHref(repoId, row.change_id)}${anchor}`} className="hover:underline [&>span]:hover:text-[var(--color-accent-primary)]">
          {name}
        </Link>
      ) : (
        name
      )}{" "}
      {t(breakVerb(row))}{" "}
      {row.path ? (
        <Link
          href={pageHref(repoId, `file_page:${row.path}`)}
          className="font-mono underline decoration-[var(--color-border-default)] decoration-dotted underline-offset-4 hover:text-[var(--color-text-primary)] hover:decoration-current"
        >
          {row.path}
        </Link>
      ) : null}
      {row.reason ? `: ${row.reason}` : null}
      {row.certainty === "uncertain" && (
        <span
          title={t("uncertainHint")}
          className="ml-1.5 rounded border border-[var(--color-border-default)] px-1 text-[10px] text-[var(--color-text-tertiary)]"
        >
          {t("uncertain")}
        </span>
      )}
      {row.change_id ? (
        <>
          {" "}
          <ChangeRef repoId={repoId} id={row.change_id} label={row.ref ?? (briefing ? refFor(briefing, row.change_id) : null)} />
        </>
      ) : null}
    </li>
  );
}

/** A theme's counts in words, largest signal first, empty ones left out. */
export function signalsText(signals: Record<string, number>, t: T): string {
  return SIGNALS.filter((k) => (signals[k] ?? 0) > 0)
    .map((k) => t(`signals.${k}`, { count: signals[k] ?? 0 }))
    .join(", ");
}

function shapeText(b: Briefing, t: T): string {
  const files = b.shape.files;
  // The counts are over the changes read for structure; a server that says how many scopes them.
  const scope = b.shape as Briefing["shape"] & { read?: number; dependencies_unread?: number; links_unread?: number };
  const read = scope.read;
  // A fact a read change could not measure is "not measured", never none (as the server's line says it).
  const unread = (count: number, measured: string | null, all: string, some: string): string | null => {
    if (!count) return measured;
    if (measured) return `${measured} ${t("shapeNotMeasuredIn", { count, read: read ?? count })}`;
    return read === undefined || count >= read ? t(all) : t(some, { count, read });
  };
  // The list stops at the first rows; a server that counts them all says how many.
  const listed = b.shape.dependencies.length;
  const total = (b.shape as Briefing["shape"] & { dependencies_total?: number }).dependencies_total;
  const deps = total ?? listed;
  const links = b.shape.links_total ?? b.shape.links.length;
  const parts = [
    (files.added ?? 0) > 0 ? t("shapeAdded", { count: files.added ?? 0 }) : null,
    (files.removed ?? 0) > 0 ? t("shapeRemoved", { count: files.removed ?? 0 }) : null,
    (files.renamed ?? 0) > 0 ? t("shapeRenamed", { count: files.renamed ?? 0 }) : null,
    // The list is capped, so a full one reads as "20+", never an exact count.
    unread(
      scope.dependencies_unread ?? 0,
      deps > 0
        ? t("shapeDependencies", {
            count: deps,
            shown: total === undefined && listed >= FACT_ROWS ? `${formatNumber(deps)}+` : formatNumber(deps),
          })
        : null,
      "shapeDependenciesUnread",
      "shapeDependenciesUnreadIn",
    ),
    unread(scope.links_unread ?? 0, links > 0 ? t("shapeLinks", { count: links }) : null, "shapeLinksUnread", "shapeLinksUnreadIn"),
  ].filter((p): p is string => p != null);
  const scoped = read !== undefined && read < b.window.changes;
  if (!parts.length) {
    if (scoped && read === 0) {
      return changesPending(b) > 0 ? t("shapeReading") : t("shapeNoneRead", { total: b.window.changes });
    }
    return scoped ? t("shapeNoneScoped", { read, total: b.window.changes }) : t("shapeNone");
  }
  return (scoped ? `${t("shapeScope", { read, total: b.window.changes })} ` : "") + parts.join(", ");
}
