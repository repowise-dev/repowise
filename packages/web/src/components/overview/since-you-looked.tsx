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
 * might break, the measured shape and how many other changes there were. A
 * repository with no changes indexed (404) or a failed request shows the
 * seven-day line alone.
 */

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { Markdown } from "@repowise-dev/ui/shared/markdown";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { OverviewSection } from "@repowise-dev/ui/overview";
import { formatDate, formatNumber } from "@repowise-dev/ui/lib/format";
import type {
  BriefingDepth,
  BriefingWindowKind,
  ChangeBriefingResponse,
} from "@/lib/api/changes";
import { useChangeBriefing } from "@/lib/hooks/use-change-briefing";
import { defaultWindow, keepSeenMarker, readVisitMarker, windowCoversVisit } from "@/lib/since-marker";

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

export function SinceYouLooked({ repoId, weekLine }: { repoId: string; weekLine: ReactNode }) {
  // undefined until read: storage exists only in the browser.
  const [marker, setMarker] = useState<string | null | undefined>(undefined);
  const [kind, setKind] = useState<BriefingWindowKind>("7d");
  const [depth, setDepth] = useState<BriefingDepth>("plain");
  useEffect(() => {
    const stored = readVisitMarker(repoId);
    setMarker(stored);
    setKind(defaultWindow(stored));
  }, [repoId]);

  const { briefing, error, notFound } = useChangeBriefing(
    marker === undefined ? null : repoId,
    kind,
    depth,
    marker ?? null,
  );
  // Only once a briefing has rendered, and only one that reaches back to the
  // visit's marker, does the reader count as having seen it.
  useEffect(() => {
    if (briefing && marker !== undefined && windowCoversVisit(marker, briefing.window)) {
      keepSeenMarker(repoId, briefing.window.until);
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
      {marker ? null : weekLine}
      <BriefingPanel
        repoId={repoId}
        briefing={briefing}
        kind={kind}
        depth={depth}
        marker={marker}
        failed={!!error && !briefing}
        onKind={setKind}
        onDepth={setDepth}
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
  const controls = (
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
        value={shownDepth}
        onChange={onDepth}
        options={[
          { value: "plain", label: t("depthPlain") },
          { value: "technical", label: t("depthTechnical"), disabledReason: modelOff ? t("depthNeedsModel") : undefined },
        ]}
      />
    </div>
  );
  return (
    <OverviewSection
      title={t("title")}
      description={current ? windowSummary(current, marker, t) : stale ? t("loading") : undefined}
      action={controls}
    >
      {shown ? (
        <div aria-busy={stale || undefined} className={stale ? "pointer-events-none opacity-50" : undefined}>
          <BriefingBody repoId={repoId} briefing={shown} marker={marker} />
        </div>
      ) : (
        <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{t(failed ? "failed" : "loading")}</p>
      )}
    </OverviewSection>
  );
}

export function windowSummary(b: Briefing, marker: string | null, t: T): string {
  const w = b.window;
  if (w.changes === 0) return "";
  const range =
    w.kind === "since"
      ? t("rangeSince", { date: formatDate(marker ?? w.since) })
      : t("rangeDays", { days: w.kind === "30d" ? 30 : 7, date: formatDate(w.until) });
  return t("summary", {
    changes: w.changes,
    range,
    production: w.production_changes,
    components: w.components_touched,
  });
}

function BriefingBody({ repoId, briefing, marker }: { repoId: string; briefing: Briefing; marker: string | null }) {
  const t = useTranslations("overview.since");
  if (briefing.window.changes === 0) {
    return (
      <p className="m-0 text-sm text-[var(--color-text-secondary)]">
        {briefing.window.kind === "since"
          ? t("nothingSince", { date: formatDate(marker ?? briefing.window.since) })
          : t("nothingInWindow")}
      </p>
    );
  }
  const notes = statusNotes(briefing, t);
  return (
    <div className="flex flex-col gap-4">
      {notes.length > 0 && (
        <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{notes.join(" ")}</p>
      )}
      {briefing.prose_status === "ready" && briefing.prose ? (
        <>
          <Prose content={linkCitations(briefing.prose, repoId)} />
          <MapLine repoId={repoId} briefing={briefing} />
        </>
      ) : (
        <Measured repoId={repoId} briefing={briefing} />
      )}
    </div>
  );
}

function statusNotes(b: Briefing, t: T): string[] {
  const notes: string[] = [];
  if (b.coverage.structure_pending > 0) notes.push(t("structurePending", { count: b.coverage.structure_pending }));
  if ((b.coverage.structure_failed ?? 0) > 0) notes.push(t("structureFailed", { count: b.coverage.structure_failed ?? 0 }));
  if (b.prose_status === "writing") notes.push(t("proseWriting"));
  if (b.prose_status === "failed") notes.push(t("proseFailed"));
  return notes;
}

/** The model's briefing, folded to a screenful with a toggle when it runs longer. */
function Prose({ content }: { content: string }) {
  const t = useTranslations("overview.since");
  const ref = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [overflows, setOverflows] = useState(false);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight + 1);
    measure();
    // A narrower window or a larger font can fold text that fit before.
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [content]);
  return (
    <div className="flex flex-col gap-2">
      <div ref={ref} className={open ? undefined : "relative max-h-[26rem] overflow-hidden"}>
        <Markdown content={content} density="narrow" />
        {!open && overflows && (
          <div
            aria-hidden
            className="pointer-events-none absolute inset-x-0 bottom-0 h-16 bg-gradient-to-t from-[var(--color-bg-root)] to-transparent"
          />
        )}
      </div>
      {(overflows || open) && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="self-start text-xs font-medium text-[var(--color-accent-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]"
        >
          {open ? t("readLess") : t("readMore")}
        </button>
      )}
      <p className="m-0 text-[11px] text-[var(--color-text-tertiary)]">{t("writtenByModel")}</p>
    </div>
  );
}

function componentName(theme: { component: string; title?: string | null }): string {
  return theme.title || theme.component;
}

/** Under the prose: the components it ranks highest, each a door to the map. */
function MapLine({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  if (briefing.themes.length === 0) return null;
  return (
    <p className="m-0 flex flex-wrap items-baseline gap-x-2 text-xs text-[var(--color-text-secondary)]">
      <span className="text-[var(--color-text-tertiary)]">{t("mostChanged")}</span>
      {briefing.themes.map((theme, i) => (
        <span key={theme.component}>
          <Link
            href={graphHref(repoId, briefing.window.kind as BriefingWindowKind, theme.component)}
            className="text-[var(--color-accent-primary)] hover:underline"
          >
            {componentName(theme)}
          </Link>
          {i < briefing.themes.length - 1 ? " ·" : null}
        </span>
      ))}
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
          {briefing.themes.map((theme) => (
            <li key={theme.component} className="flex flex-col gap-1">
              <p className="m-0 flex flex-wrap items-baseline gap-x-2 text-sm">
                <Link
                  href={graphHref(repoId, briefing.window.kind as BriefingWindowKind, theme.component)}
                  title={t("onMap", { name: componentName(theme) })}
                  className="font-medium text-[var(--color-text-primary)] hover:text-[var(--color-accent-primary)] hover:underline"
                >
                  {componentName(theme)}
                </Link>
                <span className="text-xs tabular-nums text-[var(--color-text-tertiary)]">
                  {signalsText(theme.signals, t)}
                </span>
              </p>
              <ThemeChanges repoId={repoId} theme={theme} />
            </li>
          ))}
        </ul>
      )}
      <MightBreak repoId={repoId} briefing={briefing} />
      <div className="flex flex-col gap-1">
        <p className={MICRO}>{t("shapeTitle")}</p>
        <p className="m-0 text-xs tabular-nums text-[var(--color-text-secondary)]">{shapeText(briefing, t)}</p>
      </div>
      {briefing.other_changes > 0 && (
        <Link
          href={`/repos/${repoId}/changes`}
          className="self-start text-xs text-[var(--color-accent-primary)] hover:underline"
        >
          {t("otherChanges", { count: briefing.other_changes })}
        </Link>
      )}
    </div>
  );
}

/** A theme's top changes, each to its change page: the headline when a model wrote one, else the title. */
export function ThemeChanges({ repoId, theme }: { repoId: string; theme: Briefing["themes"][number] }) {
  const t = useTranslations("overview.since");
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-xs text-[var(--color-text-secondary)]">
      {theme.changes.map((ch) => (
        <li key={ch.id} className="min-w-0 truncate">
          <Link href={changeHref(repoId, ch.id)} className="hover:text-[var(--color-text-primary)] hover:underline">
            {ch.headline || ch.title}
          </Link>
        </li>
      ))}
      {(theme.more_changes ?? 0) > 0 && (
        <li className="text-[var(--color-text-tertiary)]">{t("moreChanges", { count: theme.more_changes ?? 0 })}</li>
      )}
    </ul>
  );
}

interface BreakRow {
  change_id?: string;
  symbol?: string;
  path?: string;
  change?: string;
  reason?: string | null;
}

function MightBreak({ repoId, briefing }: { repoId: string; briefing: Briefing }) {
  const t = useTranslations("overview.since");
  return (
    <div className="flex flex-col gap-1">
      <p className={MICRO}>{t("mightBreakTitle")}</p>
      <BreakList
        repoId={repoId}
        rows={briefing.might_break}
        total={briefing.might_break_total ?? briefing.might_break.length}
      />
    </div>
  );
}

/** Public API the window removed or changed incompatibly, each with its change; a sentence when none. */
export function BreakList({
  repoId,
  rows: raw,
  total,
}: {
  repoId: string;
  rows: readonly Record<string, unknown>[];
  total: number;
}) {
  const t = useTranslations("overview.since");
  const rows = raw as readonly BreakRow[];
  if (rows.length === 0) {
    return <p className="m-0 text-xs text-[var(--color-text-secondary)]">{t("mightBreakNone")}</p>;
  }
  return (
    <ul className="m-0 flex list-none flex-col gap-0.5 p-0 text-xs text-[var(--color-text-secondary)]">
      {rows.map((row, i) => (
        <li key={`${row.change_id}-${row.path}-${row.symbol}-${i}`} className="min-w-0 [overflow-wrap:anywhere]">
          <span className="font-mono text-[var(--color-text-primary)]">{row.symbol}</span>{" "}
          {t(row.change === "removed" ? "mightBreakRemoved" : "mightBreakChanged", {
            path: row.path ?? "",
          })}
          {row.reason ? `: ${row.reason}` : null}
          {row.change_id ? (
            <>
              {" "}
              <Link href={changeHref(repoId, row.change_id)} className="font-mono text-[var(--color-accent-primary)] hover:underline">
                {shortChangeId(row.change_id)}
              </Link>
            </>
          ) : null}
        </li>
      ))}
      {total > rows.length && (
        <li className="text-[var(--color-text-tertiary)]">{t("moreBreaking", { count: total - rows.length })}</li>
      )}
    </ul>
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
  const deps = b.shape.dependencies.length;
  const links = b.shape.links_total ?? b.shape.links.length;
  const parts = [
    (files.added ?? 0) > 0 ? t("shapeAdded", { count: files.added ?? 0 }) : null,
    (files.removed ?? 0) > 0 ? t("shapeRemoved", { count: files.removed ?? 0 }) : null,
    (files.renamed ?? 0) > 0 ? t("shapeRenamed", { count: files.renamed ?? 0 }) : null,
    // The list is capped, so a full one reads as "20+", never an exact count.
    deps > 0 ? t("shapeDependencies", { count: deps, shown: deps >= FACT_ROWS ? `${formatNumber(deps)}+` : formatNumber(deps) }) : null,
    links > 0 ? t("shapeLinks", { count: links }) : null,
  ].filter((p): p is string => p != null);
  return parts.length ? parts.join(", ") : t("shapeNone");
}
