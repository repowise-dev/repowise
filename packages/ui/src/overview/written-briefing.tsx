"use client";

/**
 * The model-written briefing: the short version open, then one quiet row per
 * later section with its count and gist. Every row opens the full briefing in
 * the side sheet at that section. What might break and the code's shape are
 * always rendered from the measured facts, never only from the prose.
 */

import * as React from "react";
import { cn } from "../lib/cn";
import { formatDate } from "../lib/format";
import { AdaptivePanel } from "../shared/adaptive-panel";
import { Markdown, type MarkdownLinkRenderer } from "../shared/markdown";
import {
  briefingSections,
  citedId,
  isCitationText,
  linkCitations,
  sectionRow,
  withBreakSection,
  type BriefingSection,
} from "./briefing-prose";
import {
  BRIEFING_LABEL,
  BriefingBreaks,
  BriefingProvider,
  ChangeRef,
  MeasuredBriefing,
  MeasuredFacts,
  useBriefingView,
  type BriefingView,
} from "./change-briefing";
import { componentName, shapeText } from "./change-briefing-model";

/** The open section of the full briefing: a section's slug, `BRIEFING_TOP`, or null when closed. */
export interface BriefingSheetState {
  open: string | null;
  onOpen: (section: string | null) => void;
  title: string;
  /** The window in numbers, under the sheet's title. */
  summary: string;
}

/** Opens the sheet at its top. */
export const BRIEFING_TOP = "full";

const FOCUS = "focus-visible:rounded-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-focus-ring)]";

/** The last briefing written for this window, over an earlier set of changes. */
export interface OlderBriefing {
  prose: string;
  /** When it was written, ISO. */
  writtenAt: string;
  /** The forge refs of the changes it cites, which the current briefing may no longer hold. */
  refs?: Record<string, string> | null | undefined;
}

export interface ChangeBriefingProps extends BriefingView {
  sheet: BriefingSheetState;
  /** The host's way to have the briefing written, shown first while there is no prose. */
  offer?: React.ReactNode;
  /** Shown, with its date, while the current changes have no written briefing. */
  older?: OlderBriefing | null | undefined;
}

/** The card's body: the written briefing when there is one, else the measured one. */
export function ChangeBriefing({ sheet, offer, older, ...view }: ChangeBriefingProps) {
  const { briefing } = view;
  const ready = briefing.prose_status === "ready";
  const current = ready ? briefing.prose : null;
  const kept = ready ? null : older;
  const refs = kept?.refs;
  const shown = React.useMemo(
    () => (refs ? { ...briefing, refs: { ...refs, ...briefing.refs } } : briefing),
    [briefing, refs],
  );
  return (
    <BriefingProvider {...view} briefing={shown}>
      {current ? (
        <Written prose={current} sheet={sheet} />
      ) : kept ? (
        <Written prose={kept.prose} sheet={sheet} writtenAt={kept.writtenAt} offer={offer} />
      ) : (
        <MeasuredBriefing offer={offer} />
      )}
    </BriefingProvider>
  );
}

/**
 * Links in the prose. A cited change becomes its quiet forge ref. Every other
 * link renders as its words only: the prose is generated from repository
 * text, so a link in it is not ours.
 */
const renderLink: MarkdownLinkRenderer = (href, children) => {
  // A citation the model wrote as its own link (`[pr-12](https://…)`) is still a citation.
  const id = citedId(href) ?? (isCitationText(children) ? children : null);
  return id ? <ChangeRef id={id} /> : <>{children}</>;
};

function Written({
  prose,
  sheet,
  writtenAt,
  offer,
}: {
  prose: string;
  sheet: BriefingSheetState;
  /** Set for an older briefing: when it was written. */
  writtenAt?: string | undefined;
  offer?: React.ReactNode;
}) {
  const { text } = useBriefingView();
  const age = writtenAt ? text("olderBriefing", { date: formatDate(writtenAt) }) : null;
  // The control that opened the sheet, so closing it puts focus back there.
  const opener = React.useRef<HTMLElement | null>(null);
  const readMore = React.useRef<HTMLButtonElement | null>(null);
  const openAt = (slug: string) => (e: React.MouseEvent<HTMLElement>) => {
    opener.current = e.currentTarget;
    sheet.onOpen(slug);
  };
  const breakTitle = text("mightBreakTitle");
  const sections = React.useMemo(
    () => withBreakSection(briefingSections(linkCitations(prose)), breakTitle),
    [prose, breakTitle],
  );
  const [lead, ...rest] = sections;
  return (
    <div className="flex max-w-[80ch] flex-col gap-4">
      {offer}
      {age && <p className="m-0 text-xs text-[var(--color-text-tertiary)]">{age}</p>}
      {lead && (
        <div className="flex flex-col gap-1.5">
          <h3 className={BRIEFING_LABEL}>{lead.title ?? text("shortVersion")}</h3>
          <div className="[&_li]:text-[var(--color-text-secondary)] [&_p]:text-[var(--color-text-secondary)]">
            <Markdown content={lead.body} density="narrow" fill renderLink={renderLink} untrusted />
          </div>
        </div>
      )}
      <ul className="m-0 flex list-none flex-col p-0">
        {rest.map((section) => (
          <li key={section.slug} className="border-t border-[var(--color-border-default)]">
            <SectionButton section={section} onClick={openAt(section.slug)} />
          </li>
        ))}
      </ul>
      <button
        ref={readMore}
        type="button"
        onClick={openAt(BRIEFING_TOP)}
        aria-haspopup="dialog"
        className={cn(
          "self-start text-xs font-medium text-[var(--color-text-secondary)] underline-offset-4 hover:text-[var(--color-text-primary)] hover:underline",
          FOCUS,
        )}
      >
        {text("readMore")} <span aria-hidden>→</span>
      </button>
      <MeasuredFacts />
      <BriefingSheet
        sheet={sheet}
        sections={sections}
        age={age}
        // Opened from a row: back to that row. Opened by a link: the "read the full briefing" control.
        returnFocus={() => (opener.current?.isConnected ? opener.current : readMore.current)}
      />
    </div>
  );
}

function SectionButton({ section, onClick }: { section: BriefingSection; onClick: React.MouseEventHandler<HTMLElement> }) {
  const { briefing, text } = useBriefingView();
  const row = sectionRow(section, briefing, text);
  return (
    <button
      type="button"
      onClick={onClick}
      aria-haspopup="dialog"
      className={cn("group grid w-full grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-0.5 py-2.5 text-left", FOCUS)}
    >
      <span className="text-sm font-medium text-[var(--color-text-primary)] underline-offset-4 group-hover:underline">
        {section.title}
      </span>
      <span className="text-right font-mono text-[11px] tabular-nums text-[var(--color-text-tertiary)]">{row.count}</span>
      {row.gist && <span className="col-span-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">{row.gist}</span>}
    </button>
  );
}

/** The full briefing in the shared right side sheet, at a reading width. */
function BriefingSheet({
  sheet: { open, onOpen, title, summary },
  sections,
  age,
  returnFocus,
}: {
  sheet: BriefingSheetState;
  sections: BriefingSection[];
  /** Says an older briefing is one, or null. */
  age: string | null;
  returnFocus: () => HTMLElement | null;
}) {
  const { text } = useBriefingView();
  const body = React.useRef<HTMLDivElement>(null);
  const isOpen = open !== null;
  React.useEffect(() => {
    if (!isOpen) return;
    // The sheet mounts in a portal: wait a frame for it, then bring the section into view.
    const frame = requestAnimationFrame(() => {
      const el = open !== BRIEFING_TOP ? document.getElementById(`briefing-${open}`) : null;
      if (el && body.current?.contains(el)) {
        el.scrollIntoView?.({ block: "start" });
        // Keyboard and screen reader land where the eye does.
        el.querySelector<HTMLElement>("h3")?.focus({ preventScroll: true });
      } else body.current?.scrollTo?.({ top: 0 });
    });
    return () => cancelAnimationFrame(frame);
  }, [isOpen, open]);
  return (
    <AdaptivePanel
      open={isOpen}
      onOpenChange={(next) => !next && onOpen(null)}
      title={title}
      titleClassName="mt-0.5 text-[18px] font-semibold leading-snug text-[var(--color-text-primary)]"
      closeLabel={text("closeBriefing")}
      onCloseAutoFocus={(e) => {
        const target = returnFocus();
        if (target?.isConnected) {
          e.preventDefault();
          target.focus();
        }
      }}
    >
      <div className="flex flex-col gap-2 border-b border-[var(--color-border-default)] px-4 py-3">
        <p className="m-0 text-xs leading-relaxed text-[var(--color-text-tertiary)]">{summary}</p>
        {age && <p className="m-0 text-xs leading-relaxed text-[var(--color-text-tertiary)]">{age}</p>}
        <nav aria-label={text("sectionsNav")} className="flex flex-wrap gap-x-4 gap-y-1">
          {sections.map((s) => (
            <button
              key={s.slug}
              type="button"
              onClick={() => onOpen(s.slug)}
              aria-current={open === s.slug ? "location" : undefined}
              className={cn(
                "text-xs hover:text-[var(--color-text-primary)]",
                FOCUS,
                open === s.slug ? "font-semibold text-[var(--color-text-primary)]" : "text-[var(--color-text-secondary)]",
              )}
            >
              {s.title ?? text("shortVersion")}
            </button>
          ))}
        </nav>
      </div>
      <div ref={body} className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 pb-16 pt-5">
        <div className="flex max-w-[70ch] flex-col gap-8">
          {sections.map((s) => (
            <section key={s.slug} id={`briefing-${s.slug}`} className="flex scroll-mt-4 flex-col gap-2">
              <h3 tabIndex={-1} className="m-0 text-lg font-semibold text-[var(--color-text-primary)] focus:outline-none">
                {s.title ?? text("shortVersion")}
              </h3>
              <SheetSection section={s} older={age !== null} />
            </section>
          ))}
          <p className="m-0 border-t border-[var(--color-border-default)] pt-4 text-[11px] text-[var(--color-text-tertiary)]">
            {text("writtenByModel")}
          </p>
        </div>
      </div>
    </AdaptivePanel>
  );
}

function SheetSection({ section, older }: { section: BriefingSection; older: boolean }) {
  const { briefing, text } = useBriefingView();
  // The server writes these two sections from the same facts: the counts are said once, from the facts.
  if (section.kind === "break") return <BriefingBreaks />;
  if (section.kind === "shape") {
    // What the counts do not say: the added files the technical depth lists.
    // An older briefing lists other files than the current counts measure.
    const listed = older ? "" : section.body.split("\n").filter((line) => line.startsWith("- ")).join("\n");
    return (
      <>
        <p className="m-0 text-xs tabular-nums leading-relaxed text-[var(--color-text-secondary)]">{shapeText(briefing, text)}</p>
        {listed && <Markdown content={listed} density="reading" fill renderLink={renderLink} untrusted />}
      </>
    );
  }
  return (
    <>
      {section.body && <Markdown content={section.body} density="reading" fill renderLink={renderLink} untrusted />}
      {section.kind === "different" && <DocsLine />}
    </>
  );
}

/** The changed components, each a door to its documentation, then the map where the host has one. */
function DocsLine() {
  const { briefing, links, text, LinkComponent } = useBriefingView();
  const pages = briefing.themes.flatMap((theme) => {
    const href = links.docs(theme.root);
    return href ? [{ theme, href }] : [];
  });
  if (!pages.length && !links.map) return null;
  const link = cn("underline-offset-4 hover:text-[var(--color-text-primary)] hover:underline", FOCUS);
  return (
    <p className="m-0 mt-1 flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-[var(--color-text-secondary)]">
      {pages.length > 0 && <span className="text-[var(--color-text-tertiary)]">{text("readInWiki")}</span>}
      {pages.map(({ theme, href }) => (
        <LinkComponent key={theme.component} href={href} className={link}>
          {componentName(theme, text)}
        </LinkComponent>
      ))}
      {links.map && (
        <LinkComponent href={links.map} className={link}>
          {text("onTheMap")} <span aria-hidden>→</span>
        </LinkComponent>
      )}
    </p>
  );
}
