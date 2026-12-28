"use client";

/**
 * The knowledge graph's "since" mode: the briefing's highlighted components
 * lit on the map, every other card faint (see `since-mode.ts`).
 *
 * It shares the window, the marker and its rule with the Overview's "Since
 * you looked" panel (`since-marker.ts`, `useChangeBriefing`): a briefing shown
 * here that reaches back to the marker moves it too. The lit set feeds the canvas's existing
 * highlight, the dimming the map key's container pick uses, so there is one
 * way a card goes faint.
 */

import { useEffect, useMemo, useState } from "react";
import { parseAsBoolean, parseAsString, useQueryState } from "nuqs";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { BreakRows, BriefingProvider, ChangeRows, noBreaksText, signalsText, type BreakRow } from "@repowise-dev/ui/overview";
import { Segmented } from "@repowise-dev/ui/shared/segmented";
import { formatDate } from "@repowise-dev/ui/lib/format";
import type { ZoomMap, ZoomNode } from "@repowise-dev/ui/zoom";
import type { BriefingWindowKind, ChangeBriefingResponse } from "@/lib/api/changes";
import { useChangeBriefing } from "@/lib/hooks/use-change-briefing";
import { defaultWindow, keepSeenMarker, markerDate, readVisitMarker, windowCoversVisit } from "@/lib/since-marker";
import { briefingLinks, windowSummary } from "@/components/overview/since-you-looked";
import { componentsOf, sinceLight, type SinceLight } from "./since-mode";
import { ACTION_LINK } from "@repowise-dev/ui/shared/link-styles";

const WINDOWS: readonly BriefingWindowKind[] = ["since", "7d", "30d"];
const NO_COMPONENTS: string[] = [];

export function isWindowKind(value: string | null | undefined): value is BriefingWindowKind {
  return WINDOWS.includes(value as BriefingWindowKind);
}

/** How often, and how many times, a linked component's card is opened before the canvas can frame it. */
const OPEN_RETRY_MS = 150;
const OPEN_TRIES = 20;

const MICRO = "font-mono text-[10px] uppercase tracking-[0.12em] text-[var(--color-text-tertiary)]";

/** The window a page opens on: the link's, unless it asks for `since` with no marker. */
export function openingWindow(asked: BriefingWindowKind | null, marker: string | null): BriefingWindowKind {
  if (asked && (asked !== "since" || marker)) return asked;
  return defaultWindow(marker);
}

export interface ZoomSince {
  marker: string | null;
  kind: BriefingWindowKind;
  setKind: (kind: BriefingWindowKind) => void;
  briefing: ChangeBriefingResponse | undefined;
  notFound: boolean;
  /** The briefing could not be loaded (other than no changes indexed). */
  failed: boolean;
  light: SinceLight | null;
}

/** The briefing when it is for `kind`; another window's is still on screen while the new one loads. */
function forWindow(b: ChangeBriefingResponse | undefined, kind: BriefingWindowKind) {
  return b && b.window.kind === kind ? b : undefined;
}

function loadFailed(error: unknown, briefing: ChangeBriefingResponse | undefined, notFound: boolean): boolean {
  return !!error && !briefing && !notFound;
}

/** The Overview's rule, here too: a shown briefing that reaches back to the visit's marker moves it. */
function useKeepMarker(repoId: string, marker: string | null | undefined, briefing: ChangeBriefingResponse | undefined) {
  useEffect(() => {
    if (briefing && marker !== undefined && windowCoversVisit(marker, briefing.window)) {
      keepSeenMarker(repoId, briefing.window);
    }
  }, [repoId, marker, briefing]);
}

/**
 * The briefing and its lit cards while `on`. `initialKind` (from the link
 * that opened the page) wins over the default window; a `since` window
 * without a marker falls back to seven days.
 */
export function useZoomSince(
  repoId: string,
  zoomMap: ZoomMap | undefined,
  on: boolean,
  initialKind: BriefingWindowKind | null,
): ZoomSince {
  const [marker, setMarker] = useState<string | null | undefined>(undefined);
  const [kind, setKind] = useState<BriefingWindowKind>("7d");
  useEffect(() => {
    if (!on || marker !== undefined) return;
    const stored = readVisitMarker(repoId);
    setMarker(stored);
    setKind(openingWindow(initialKind, stored));
  }, [on, repoId, marker, initialKind]);

  const { briefing, notFound, error } = useChangeBriefing(
    on && marker !== undefined ? repoId : null,
    kind,
    "plain",
    marker ?? null,
  );
  const current = forWindow(briefing, kind);
  const light = useMemo(
    () => (zoomMap && current ? sinceLight(zoomMap.nodes, current.ranked, current.roots) : null),
    [zoomMap, current],
  );
  useKeepMarker(repoId, marker, current);
  return { marker: marker ?? null, kind, setKind, briefing: current, notFound, failed: loadFailed(error, briefing, notFound), light };
}

/** The header's switch, and the window picker while it is on. */
export function ZoomSinceToggle({
  on,
  onChange,
  since,
}: {
  on: boolean;
  onChange: (on: boolean) => void;
  since: ZoomSince;
}) {
  const t = useTranslations("zoom.since");
  const o = useTranslations("overview.since");
  return (
    <div className="flex flex-wrap items-center gap-2">
      <label className="flex items-center gap-2 text-xs text-[var(--color-text-secondary)]">
        <input
          type="checkbox"
          checked={on}
          onChange={(event) => onChange(event.target.checked)}
          className="h-4 w-4 rounded border-[var(--color-border-default)] accent-[var(--color-control-selected)]"
        />
        {t("toggle")}
      </label>
      {on && (
        <Segmented<BriefingWindowKind>
          label={o("windowLabel")}
          value={since.kind}
          onChange={since.setKind}
          options={[
            { value: "since", label: o("windowSince"), disabledReason: since.marker ? undefined : o("windowSinceFirst") },
            { value: "7d", label: o("window7d") },
            { value: "30d", label: o("window30d") },
          ]}
        />
      )}
    </div>
  );
}

function SinceStatus({ since }: { since: ZoomSince }) {
  const t = useTranslations("zoom.since");
  const o = useTranslations("overview.since");
  const b = since.briefing;
  if (since.notFound) return <p className="m-0 text-xs text-[var(--color-text-secondary)]">{t("noChanges")}</p>;
  if (since.failed) return <p className="m-0 text-xs text-[var(--color-text-secondary)]">{t("failed")}</p>;
  if (!b) return <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{o("loading")}</p>;
  if (b.window.changes === 0) {
    return (
      <p className="m-0 text-xs text-[var(--color-text-secondary)]">
        {b.window.kind === "since" ? o("nothingSince", { date: formatDate(markerDate(since.marker) ?? b.window.since) }) : o("nothingInWindow")}
      </p>
    );
  }
  return (
    <p className="m-0 text-xs leading-relaxed text-[var(--color-text-secondary)]">{windowSummary(b, since.marker, o)}</p>
  );
}

/**
 * Beside the map while nothing is selected: the window in one line, then the
 * lit components, each a button that selects its card. A component the map
 * cannot place is listed without one.
 */
export function ZoomSincePanel({ since, onPick }: { since: ZoomSince; onPick: (cardId: string) => unknown }) {
  const t = useTranslations("zoom.since");
  const o = useTranslations("overview.since");
  const themes = since.briefing?.themes ?? [];
  // Say what the canvas does: only components it placed are lit.
  const placed = themes.filter((th) => since.light?.cardOf.has(th.component)).length;
  return (
    <aside
      aria-label={t("panelLabel")}
      className="absolute right-3 top-3 z-10 flex max-h-[calc(100%-1.5rem)] w-72 max-w-[calc(100%-1.5rem)] flex-col gap-2 overflow-auto rounded-lg border border-[var(--color-border-default)] bg-[var(--color-bg-surface)] p-3 shadow-lg"
    >
      <span className={MICRO}>{t("toggle")}</span>
      <SinceStatus since={since} />
      {themes.length > 0 && (
        <>
          {placed > 0 && (
            <p className="m-0 text-[11px] text-[var(--color-text-tertiary)]">{t("litNote", { count: placed })}</p>
          )}
          <ul className="m-0 flex list-none flex-col gap-1 p-0">
            {themes.map((theme) => {
              const card = since.light?.cardOf.get(theme.component);
              const name = theme.title || theme.component;
              return (
                <li key={theme.component} className="flex flex-col">
                  {card ? (
                    <button
                      type="button"
                      onClick={() => onPick(card)}
                      className={`self-start text-left text-[13px] font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)] ${ACTION_LINK}`}
                    >
                      {name}
                    </button>
                  ) : (
                    <span className="text-[13px] font-medium text-[var(--color-text-primary)]">
                      {name} <span className="font-normal text-[var(--color-text-tertiary)]">{t("notOnMap")}</span>
                    </span>
                  )}
                  <span className="text-[11px] tabular-nums text-[var(--color-text-tertiary)]">
                    {signalsText(theme.signals, o)}
                  </span>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </aside>
  );
}

/** The detail sheet's sections for a lit card, one per component it stands for. */
export function ZoomSinceSections({
  repoId,
  briefing,
  components,
}: {
  repoId: string;
  briefing: ChangeBriefingResponse | undefined;
  components: readonly string[];
}) {
  return (
    <>
      {components.map((c) => (
        <ZoomSinceSection key={c} repoId={repoId} briefing={briefing} component={c} />
      ))}
    </>
  );
}

/** The detail sheet's section for a lit card: its component's changes, counts and what might break there. */
export function ZoomSinceSection({
  repoId,
  briefing,
  component,
}: {
  repoId: string;
  briefing: ChangeBriefingResponse | undefined;
  /** The selected card's component; none renders nothing. */
  component: string | undefined;
}) {
  const t = useTranslations("zoom.since");
  const o = useTranslations("overview.since");
  const theme = component ? briefing?.themes.find((th) => th.component === component) : undefined;
  if (!briefing || !theme) return null;
  const rows = (briefing.might_break as BreakRow[]).filter((row) => row.component === component);
  const capped = (briefing.might_break_total ?? 0) > briefing.might_break.length;
  return (
    <section className="flex flex-col gap-2 border-t border-[var(--color-border-default)] pt-3">
      <span className={MICRO}>{t("sectionTitle", { name: theme.title || theme.component })}</span>
      <p className="m-0 text-[12px] tabular-nums text-[var(--color-text-secondary)]">{signalsText(theme.signals, o)}</p>
      <BriefingProvider
        briefing={briefing}
        links={briefingLinks(repoId, briefing.window.kind as BriefingWindowKind)}
        text={o}
        LinkComponent={Link}
      >
        <ChangeRows changes={theme.changes} />
        {(theme.more_changes ?? 0) > 0 && (
          <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{o("moreChanges", { count: theme.more_changes ?? 0 })}</p>
        )}
        <span className={MICRO}>{o("mightBreakTitle")}</span>
        {rows.length > 0 && <BreakRows rows={rows} />}
        {/* A capped list may hold none of this component's rows; never claim "nothing" then. */}
        {rows.length === 0 && !capped && (
          <p className="m-0 text-xs text-[var(--color-text-secondary)]">{noBreaksText(briefing, o)}</p>
        )}
      </BriefingProvider>
      {capped && <p className="m-0 text-[11px] text-[var(--color-text-tertiary)]">{t("breakCapped")}</p>}
    </section>
  );
}

/**
 * The page's side of the mode: on/off, window and component from the URL (the
 * Overview's component links set all three), the dimming the canvas gets (the
 * lit cards while on, else the map key's container pick), the component of
 * the selected card, and the named component's card opened once placed.
 */
export function useGraphSince({
  repoId,
  zoomMap,
  selected,
  containerIds,
  setContainer,
  open,
}: {
  repoId: string;
  zoomMap: ZoomMap | undefined;
  selected: ZoomNode | null;
  containerIds: ReadonlySet<string> | null;
  /** The map key's container pick; since mode and a pick replace each other. */
  setContainer: (container: string | null) => void;
  /** Select and fly to a card; false while the canvas cannot frame it yet. */
  open: (cardId: string) => boolean;
}) {
  const [on, setOn] = useQueryState(
    "since",
    parseAsBoolean.withDefault(false).withOptions({ history: "replace", shallow: true }),
  );
  const [windowParam, setWindowParam] = useQueryState(
    "window",
    parseAsString.withOptions({ history: "replace", shallow: true }),
  );
  const [componentParam, setComponentParam] = useQueryState(
    "component",
    parseAsString.withOptions({ history: "replace", shallow: true }),
  );
  const read = useZoomSince(repoId, zoomMap, on, isWindowKind(windowParam) ? windowParam : null);
  // The picked window goes in the URL too, so a reload or a shared link keeps it.
  const since: ZoomSince = {
    ...read,
    setKind: (kind) => {
      read.setKind(kind);
      void setWindowParam(kind);
    },
  };
  const placed = since.light ? (since.light.cardOf.get(componentParam ?? "") ?? null) : undefined;
  useEffect(() => {
    // Wait for the lit cards; a component they do not place drops the param,
    // so a later window change never opens it unasked.
    if (!componentParam || placed === undefined) return;
    if (placed === null) {
      void setComponentParam(null);
      return;
    }
    const card = placed;
    // The canvas lays the map out after its first frame; try again until it can frame the card.
    let tries = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const attempt = () => {
      if (open(card) || ++tries >= OPEN_TRIES) void setComponentParam(null);
      else timer = setTimeout(attempt, OPEN_RETRY_MS);
    };
    attempt();
    return () => clearTimeout(timer);
  }, [componentParam, placed, open, setComponentParam]);
  return {
    on,
    setOn: (next: boolean) => {
      // One dimming at a time: the lit cards replace a picked container.
      if (next) setContainer(null);
      // A linked component belongs to the visit that opened it, not a later switch-on.
      else void setComponentParam(null);
      void setOn(next || null);
    },
    pickContainer: (next: string | null) => {
      setContainer(next);
      if (next) void setOn(null);
    },
    since,
    highlightIds: on ? (since.light?.highlightIds ?? null) : containerIds,
    components: on && selected ? componentsOf(since.light, selected.id) : NO_COMPONENTS,
  };
}
